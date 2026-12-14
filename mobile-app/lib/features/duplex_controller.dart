import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/foundation.dart';
import 'package:livekit_client/livekit_client.dart';
// LiveKit 2.8 exposes the native PCM capture implementation but does not
// export a RemoteAudioTrack wrapper. Keep this adapter on the pinned SDK.
// ignore: implementation_imports
import 'package:livekit_client/src/audio/audio_frame_capture.dart'
    show AudioFrameCapture, createAudioFrameCapture;

import '../data/credentials.dart';
import '../data/duplex_repository.dart';
import '../models/duplex_wire.dart';
import 'local_vad.dart';
import 'session_controller.dart';

enum DuplexPhase {
  idle,
  connecting,
  listening,
  thinking,
  speaking,
  interrupted,
  denied,
  failed,
}

final class DuplexState {
  const DuplexState(this.phase, [this.transcript = '']);
  final DuplexPhase phase;
  final String transcript;
}

class DuplexController extends ChangeNotifier {
  DuplexController(this.session, this.repo, this.prepareMic) {
    session.addListener(_sessionChanged);
  }

  final SessionController session;
  final DuplexRepository repo;
  final Future<bool> Function() prepareMic;
  DuplexState state = const DuplexState(DuplexPhase.idle);
  static const topic = 'ave.duplex.v1';
  Credentials? _credentials;
  String? _id, _turn, _sid;
  Room? _room;
  EventsListener<RoomEvent>? _listener;
  void Function()? _removeTap;
  LocalVad? _vad;
  RemoteTrackPublication? _output;
  AudioFrameCapture? _replyTap;
  StreamSubscription<AudioFrame>? _replyFrames;
  Stopwatch? _firstAudio;
  Timer? _expiry;
  var _generation = 0;
  var _sessionGeneration = 0;
  var _seq = 0;
  var _last = 0;
  var _epoch = 0;
  var _dead = false;
  var _muted = false;
  var _closing = false;
  Map<String, Object?>? releaseOffer;
  bool draftReady = false;
  bool get active => _room != null || state.phase == DuplexPhase.connecting;

  void _set(DuplexPhase phase, [String transcript = '']) {
    if (_dead) return;
    if (phase != DuplexPhase.thinking) releaseOffer = null;
    state = DuplexState(phase, transcript);
    notifyListeners();
  }

  void _sessionChanged() {
    if (_credentials != null &&
        (!session.state.online ||
            _sessionGeneration != session.credentialEpoch)) {
      unawaited(stop());
    }
  }

  Future<void> start() async {
    if (_dead ||
        _closing ||
        _room != null ||
        state.phase == DuplexPhase.connecting ||
        !session.state.online) {
      return;
    }
    final generation = ++_generation;
    _sessionGeneration = session.credentialEpoch;
    _set(DuplexPhase.connecting);
    try {
      final credentials = await session.authForOperation(
        const Duration(seconds: 630),
      );
      if (generation != _generation) return;
      if (!await prepareMic()) {
        if (generation == _generation) _set(DuplexPhase.denied);
        return;
      }
      if (generation != _generation ||
          _sessionGeneration != session.credentialEpoch) {
        return;
      }
      final grant = await repo.open(credentials);
      final id = grant['session_id']! as String;
      if (generation != _generation ||
          _sessionGeneration != session.credentialEpoch) {
        await repo.close(credentials, id);
        return;
      }
      _credentials = credentials;
      _id = id;
      _seq = 0;
      _last = 0;
      _epoch = 0;
      _turn = null;
      _muted = false;
      _firstAudio = null;
      final room = Room(
        roomOptions: const RoomOptions(
          defaultAudioCaptureOptions: AudioCaptureOptions(
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            highPassFilter: true,
          ),
        ),
      );
      _room = room;
      _listener = room.createListener()
        ..on<DataReceivedEvent>(_data)
        ..on<TrackPublishedEvent>((_) => unawaited(_attach()))
        ..on<TrackSubscribedEvent>((event) {
          if (_muted || event.publication.sid != _sid) {
            unawaited(event.track.disable());
          } else if (event.track case final RemoteAudioTrack track) {
            unawaited(_watchReply(track, event.publication.sid));
          }
        })
        ..on<TrackUnpublishedEvent>((event) {
          if (!_muted &&
              event.participant.identity == 'w-$_id' &&
              event.publication.sid == _sid) {
            final sid = _sid;
            _sid = null;
            _output = null;
            unawaited(_stopReplyTap());
            if (sid != null) unawaited(_send('played', {'track_sid': sid}));
          }
        })
        ..on<RoomDisconnectedEvent>((_) {
          if (!_closing) unawaited(stop(DuplexPhase.failed));
        })
        ..on<RoomReconnectingEvent>((_) {
          if (!_closing) unawaited(stop(DuplexPhase.failed));
        });
      await room
          .connect(
            grant['wss_url']! as String,
            grant['token']! as String,
            connectOptions: const ConnectOptions(
              autoSubscribe: false,
              rtcConfiguration: RTCConfiguration(iceServers: []),
            ),
          )
          .timeout(const Duration(seconds: 15));
      if (generation != _generation) return;
      final mic = await room.localParticipant!.setMicrophoneEnabled(true);
      if (generation != _generation) return;
      if (mic?.track case final LocalAudioTrack track) {
        final vad = _vad = LocalVad();
        final block = Int16List(320);
        var offset = 0;
        _removeTap = track.addAudioRenderer(
          options: const AudioRendererOptions(sampleRate: 16000),
          onFrame: (frame) {
            if (generation != _generation ||
                frame.sampleRate != 16000 ||
                frame.channels != 1) {
              return;
            }
            final bytes = ByteData.sublistView(frame.data);
            for (var i = 0; i + 1 < bytes.lengthInBytes; i += 2) {
              block[offset++] = bytes.getInt16(i, Endian.little);
              if (offset == block.length) {
                offset = 0;
                final before = vad.speaking;
                if (vad.feed(block)) _interrupt();
                if (before && !vad.speaking) {
                  _firstAudio = Stopwatch()..start();
                }
              }
            }
          },
        );
      } else {
        await stop(DuplexPhase.denied);
        return;
      }
      _expiry = Timer(
        DateTime.parse(
          grant['session_expires_at']! as String,
        ).difference(DateTime.now()),
        () => unawaited(stop()),
      );
      if (state.phase == DuplexPhase.connecting) _set(DuplexPhase.listening);
    } on Object {
      if (generation == _generation) await stop(DuplexPhase.failed);
    }
  }

  void _data(DataReceivedEvent event) {
    if (event.topic != topic || event.participant?.identity != 'w-$_id') return;
    try {
      final frame = decodeDuplex('VoiceFrame', utf8.decode(event.data));
      if (frame['session_id'] != _id) return;
      final seq = frame['seq']! as int;
      if (seq <= _last) return;
      if (seq != ++_last) {
        throw const FormatException('Voice control sequence gap');
      }
      final epoch = frame['epoch']! as int;
      if (epoch < _epoch) return;
      final payload = frame['payload']! as Map<String, Object?>;
      if (frame['type'] == 'listening') {
        if (epoch <= _epoch) return;
        unawaited(_silence());
        _epoch = epoch;
        _turn = frame['turn']! as String;
        draftReady = false;
        _muted = false;
        _set(DuplexPhase.listening);
        return;
      }
      if (epoch != _epoch || frame['turn'] != _turn) return;
      switch (frame['type']) {
        case 'transcript':
          _set(DuplexPhase.thinking, payload['text']! as String);
        case 'job_draft_ready':
          if (!_muted) {
            draftReady = true;
            notifyListeners();
          }
        case 'release_offer':
          if (!_muted && state.phase == DuplexPhase.thinking) {
            releaseOffer = payload;
            notifyListeners();
          }
        case 'answer':
          if (_muted) return;
          _sid = payload['track_sid']! as String;
          _set(DuplexPhase.speaking, state.transcript);
          unawaited(_attach());
        case 'end':
          unawaited(_silence());
          _set(switch (payload['reason']) {
            'interrupted' => DuplexPhase.interrupted,
            'denied' => DuplexPhase.denied,
            'error' => DuplexPhase.failed,
            _ => DuplexPhase.listening,
          }, state.transcript);
      }
    } on FormatException {
      unawaited(stop(DuplexPhase.failed));
    }
  }

  Future<Map<String, Object?>> readDraft() async {
    final credentials = _credentials;
    final id = _id;
    final turn = _turn;
    if (!draftReady ||
        _muted ||
        credentials == null ||
        id == null ||
        turn == null) {
      throw const FormatException('Draft expired');
    }
    final draft = await repo.draft(credentials, id, turn);
    if (_turn != turn || !draftReady || _muted || draft['request_id'] != turn) {
      throw const FormatException('Draft expired');
    }
    return draft;
  }

  Future<String> submitDraft(Map<String, Object?> draft) async {
    final current = await readDraft();
    if (jsonEncode(current) != jsonEncode(draft)) {
      throw const FormatException('Draft changed');
    }
    final job = await session.submitJob(draft);
    draftReady = false;
    notifyListeners();
    return job;
  }

  Future<void> release() async {
    final offer = releaseOffer;
    final credentials = _credentials;
    final id = _id;
    final turn = _turn;
    if (offer == null ||
        credentials == null ||
        id == null ||
        turn == null ||
        _muted) {
      return;
    }
    releaseOffer = null;
    notifyListeners();
    await repo.release(credentials, id, {
      'turn': turn,
      for (final key in ['digest', 'provider', 'origin']) key: offer[key],
    });
  }

  Future<void> _attach() async {
    if (_muted || _sid == null || _output != null) return;
    final worker = _room?.remoteParticipants.values
        .where((p) => p.identity == 'w-$_id')
        .firstOrNull;
    final output = worker?.audioTrackPublications
        .where((p) => p.sid == _sid)
        .firstOrNull;
    if (output == null || output.source != TrackSource.microphone) return;
    _output = output;
    try {
      await output.subscribe();
      if (_muted || !identical(_output, output)) await output.unsubscribe();
    } on Object {
      if (!_closing) await stop(DuplexPhase.failed);
    }
  }

  Future<void> _watchReply(RemoteAudioTrack track, String sid) async {
    final tap = createAudioFrameCapture();
    try {
      final started = await tap.start(
        track: track.mediaStreamTrack,
        rendererId: 'ave-$sid',
        sampleRate: 24000,
        channels: 1,
        format: AudioFormat.Int16,
      );
      if (!started || sid != _sid || _muted) {
        await tap.stop();
        return;
      }
      _replyTap = tap;
      _replyFrames = tap.frameStream.listen((frame) {
        if (sid != _sid || _muted) return;
        _vad?.observeReply(frame.data);
        final elapsed = _firstAudio;
        if (elapsed == null || !frame.data.any((byte) => byte != 0)) {
          return;
        }
        _firstAudio = null;
        unawaited(
          _send('timing', {
            'kind': 'first_audio',
            'ms': elapsed.elapsedMilliseconds.clamp(0, 60000),
          }),
        );
      });
    } on Object {
      await tap.stop();
    }
  }

  Future<void> _stopReplyTap() async {
    final frames = _replyFrames;
    final tap = _replyTap;
    _replyFrames = null;
    _replyTap = null;
    try {
      await frames?.cancel();
      await tap?.stop();
    } on Object {
      // Losing a timing sample has no impact on the audio gate.
    }
  }

  Future<void> _silence() async {
    final output = _output;
    _output = null;
    _sid = null;
    unawaited(_stopReplyTap());
    if (output != null) {
      try {
        await output.track?.disable();
        await output.unsubscribe();
      } on Object {
        if (!_closing) unawaited(stop(DuplexPhase.failed));
      }
    }
  }

  void _interrupt() {
    if (_muted || state.phase != DuplexPhase.speaking) {
      return;
    }
    _muted = true;
    _firstAudio = null;
    draftReady = false;
    final elapsed = Stopwatch()..start();
    final silence = _silence();
    _set(DuplexPhase.interrupted, state.transcript);
    unawaited(_send('interrupt', {}));
    unawaited(
      silence.then((_) {
        if (_muted) {
          return _send('timing', {
            'kind': 'local_mute',
            'ms': elapsed.elapsedMilliseconds,
          });
        }
      }),
    );
  }

  Future<void> _send(String kind, Map<String, Object?> payload) async {
    final participant = _room?.localParticipant;
    if (participant == null || _id == null || _turn == null) return;
    final bytes = utf8.encode(
      jsonEncode({
        'v': 1,
        'session_id': _id,
        'seq': ++_seq,
        'turn': _turn,
        'epoch': _epoch,
        'type': kind,
        'payload': payload,
      }),
    );
    try {
      await participant.publishData(
        bytes,
        topic: topic,
        reliable: true,
        destinationIdentities: ['w-$_id'],
      );
    } on Object {
      unawaited(stop(DuplexPhase.failed));
    }
  }

  Future<void> stop([DuplexPhase phase = DuplexPhase.idle]) async {
    if (_closing) return;
    _closing = true;
    _generation++;
    _expiry?.cancel();
    _removeTap?.call();
    _removeTap = null;
    _vad = null;
    _firstAudio = null;
    final credentials = _credentials;
    final id = _id;
    final room = _room;
    final listener = _listener;
    _credentials = null;
    _id = null;
    _room = null;
    draftReady = false;
    _listener = null;
    _muted = true;
    try {
      await _silence();
      await listener?.dispose();
      await room?.disconnect();
      await room?.dispose();
    } on Object {
      phase = DuplexPhase.failed;
    } finally {
      if (credentials != null && id != null) {
        try {
          await repo.close(credentials, id).timeout(const Duration(seconds: 3));
        } on Object {
          // The server also expires calls and removes disconnected participants.
        }
      }
      _closing = false;
      _set(phase);
    }
  }

  @override
  void dispose() {
    _dead = true;
    session.removeListener(_sessionChanged);
    unawaited(stop());
    super.dispose();
  }
}
