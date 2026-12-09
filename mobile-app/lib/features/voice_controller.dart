import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';

import '../data/hub_transport.dart';
import '../data/voice_repository.dart';
import '../models/client_state.dart';
import 'session_controller.dart';

class VoiceController extends ChangeNotifier {
  VoiceController(this.session, this.repository, this.nonce)
    : _epoch = session.credentialEpoch {
    session.addListener(_connection);
  }

  final SessionController session;
  final VoiceRepository repository;
  final NonceSource nonce;
  VoiceState _state = const VoiceState(VoicePhase.idle);
  VoiceState get state => _state;
  Timer? _deadline;
  CancelToken? _upload;
  Uint8List? _note;
  int _generation = 0;
  int _epoch;
  bool _disposed = false;
  bool _spoken = true;
  bool _preparing = false;

  void _set(VoiceState value) {
    if (_disposed) return;
    _state = value;
    notifyListeners();
  }

  Future<void> start({required bool spoken}) async {
    if (_preparing ||
        !session.state.online ||
        !{
          VoicePhase.idle,
          VoicePhase.failed,
          VoicePhase.ready,
        }.contains(state.phase)) {
      return;
    }
    final gen = ++_generation;
    _note = null;
    _spoken = spoken;
    _preparing = true;
    _set(const VoiceState(VoicePhase.requestingPermission));
    try {
      await repository.media.cancel();
      final allowed = await repository.media.permission();
      if (gen != _generation) return;
      if (!allowed) {
        _set(
          const VoiceState(
            VoicePhase.failed,
            error: 'Microphone permission denied',
          ),
        );
        return;
      }
      await repository.media.start();
      if (gen != _generation) {
        await repository.media.cancel();
        return;
      }
      _set(const VoiceState(VoicePhase.recording));
      _deadline = Timer(
        const Duration(seconds: 30),
        () => unawaited(release()),
      );
    } on Object {
      if (gen == _generation) {
        _set(
          const VoiceState(
            VoicePhase.failed,
            error: 'Could not start recording',
          ),
        );
      }
    } finally {
      _preparing = false;
    }
  }

  Future<void> release() async {
    if (state.phase == VoicePhase.requestingPermission) {
      await cancel();
      return;
    }
    if (state.phase != VoicePhase.recording) return;
    final gen = _generation;
    _deadline?.cancel();
    _set(const VoiceState(VoicePhase.processing));
    try {
      final note = await repository.media.stop();
      if (gen != _generation) return;
      _note = note;
      await retry();
    } on Object {
      if (gen == _generation) {
        _set(
          const VoiceState(
            VoicePhase.failed,
            error: 'Record at least one second',
          ),
        );
      }
    }
  }

  bool get canRetry => _note != null;

  Future<void> retry() async {
    final note = _note;
    if (note == null || _upload != null) return;
    final gen = _generation;
    final cancel = _upload = CancelToken();
    _set(VoiceState(VoicePhase.uploading, total: note.length));
    try {
      final credentials = await session.auth();
      if (gen != _generation) return;
      final response = await repository.upload(
        credentials,
        nonce(),
        note,
        _spoken,
        (sent, total) {
          if (gen == _generation) {
            _set(
              VoiceState(
                sent >= total && total > 0
                    ? VoicePhase.processing
                    : VoicePhase.uploading,
                sent: sent,
                total: total,
              ),
            );
          }
        },
        cancel,
      );
      if (gen == _generation) {
        _note = null;
        _set(VoiceState(VoicePhase.ready, response: response));
      }
    } on Object {
      if (gen == _generation) {
        _set(
          const VoiceState(
            VoicePhase.failed,
            error: 'Could not send the voice note',
          ),
        );
      }
    } finally {
      if (identical(_upload, cancel)) _upload = null;
    }
  }

  Future<void> play() async {
    final response = state.response;
    final audio = response?.audioWavB64;
    if (audio == null) return;
    final gen = _generation;
    try {
      await repository.media.play(audio);
    } on Object {
      if (gen == _generation) {
        _set(
          VoiceState(
            VoicePhase.ready,
            response: response,
            error: 'Playback failed',
          ),
        );
      }
    }
  }

  Future<void> cancel() async {
    _generation++;
    _deadline?.cancel();
    _upload?.cancel();
    _upload = null;
    _note = null;
    _set(const VoiceState(VoicePhase.idle));
    try {
      await repository.media.cancel();
    } on Object {
      /* The UI is already reset. */
    }
  }

  void _connection() {
    if (session.state.phase == SessionPhase.paused ||
        _epoch != session.credentialEpoch) {
      _epoch = session.credentialEpoch;
      unawaited(cancel());
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _generation++;
    _deadline?.cancel();
    _upload?.cancel();
    session.removeListener(_connection);
    unawaited(repository.media.dispose());
    super.dispose();
  }
}
