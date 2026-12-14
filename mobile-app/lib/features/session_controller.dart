import 'dart:async';
import 'dart:math';

import 'package:flutter/foundation.dart';

import '../data/chat_repository.dart';
import '../data/credentials.dart';
import '../data/hub_transport.dart';
import '../data/pairing_repository.dart';
import '../models/client_state.dart';
import '../models/client_wire.dart';
import '../models/wire_codec.dart';

class SessionController extends ChangeNotifier {
  SessionController(this.storage, this.chat, {double Function()? jitter})
    : jitter = jitter ?? Random().nextDouble;

  final SecureCredentials storage;
  final ChatRepository chat;
  final double Function() jitter;
  SessionState _state = const SessionState(SessionPhase.unconfigured);
  SessionState get state => _state;
  final _frames = StreamController<WireModel>.broadcast(sync: true);
  Stream<WireModel> get frames => _frames.stream;
  final _notices = <String, JobNotice>{};
  final _closedJobs = <String>{};
  bool closedJob(String id) => _closedJobs.contains(id);
  List<JobNotice> get notices => List.unmodifiable(_notices.values);
  bool get operator => PrivateHubTransport.operatorSocket(_socket);
  HubSocket? _socket;
  Credentials? _active;
  Timer? _retry;
  Timer? _rotate;
  DateTime? _readyAt;
  bool _renewedAfterDenial = false;
  int _generation = 0;
  int _credentialEpoch = 0;
  int get credentialEpoch => _credentialEpoch;
  int _attempt = 0;
  bool _paused = false;
  bool _ended = false;
  bool _saving = false;
  bool _classifiedClose = false;

  void _show(SessionPhase phase, {bool clear = false, String? error}) {
    if (_ended) return;
    if (clear) {
      _notices.clear();
      _closedJobs.clear();
    }
    _state = SessionState(
      phase,
      devices: clear ? null : state.devices,
      error: error,
    );
    notifyListeners();
  }

  void _invalidate() {
    _generation++;
    _retry?.cancel();
    _rotate?.cancel();
    _readyAt = null;
    final old = _socket;
    _socket = null;
    if (old != null) unawaited(old.close());
  }

  Future<Credentials> auth() async {
    final value = await storage.read();
    if (_paused ||
        value == null ||
        !(value.expiresAt?.isAfter(chat.clock()) ?? false)) {
      throw const HubFailure(401, 'unauthenticated');
    }
    final current = _active;
    if (current != null && !current.matches(value)) {
      if (!current.sameDevice(value)) {
        _credentialEpoch++;
        _active = value;
        reconnect();
        throw const HubFailure(401, 'credentials_rotated');
      }
      _active = value;
      reconnect();
    }
    return value;
  }

  Future<void> pair(String origin, String bundle) async {
    final credentials = storage;
    if (credentials is! PairedCredentials) {
      throw StateError('Pairing unavailable');
    }
    await credentials.pairing.pair(origin, bundle);
    await credentials.legacy.clear();
    _active = null;
    _credentialEpoch++;
    reconnect();
  }

  Future<void> provision(String origin, String token) async {
    if (_saving || _paused) return;
    _saving = true;
    HubSocket? candidate;
    StreamIterator<Object?>? incoming;
    final generation = _generation;
    try {
      final value = Credentials(origin, token);
      candidate = await chat.connect(value);
      incoming = StreamIterator(candidate.events);
      await _ready(incoming);
      if (_ended || _paused || generation != _generation) return;
      await storage.write(value);
      _active = value;
      _credentialEpoch++;
      _state = const SessionState(SessionPhase.connecting);
      if (!_paused) reconnect();
    } finally {
      _saving = false;
      if (incoming != null) await incoming.cancel();
      if (candidate != null) await candidate.close();
    }
  }

  Future<Ready> _ready(StreamIterator<Object?> iterator) async {
    if (!await iterator.moveNext().timeout(const Duration(seconds: 10))) {
      throw const HubFailure(0, 'connection_failed');
    }
    final payload = chat.decodeFrame(iterator.current).payload;
    if (payload is! Ready) throw const FormatException('Expected ready frame');
    return payload;
  }

  void reconnect() {
    _attempt = 0;
    _classifiedClose = false;
    _start();
  }

  void _start() {
    if (_paused || _ended) return;
    _invalidate();
    unawaited(_connect(_generation));
  }

  Future<void> _connect(int generation) async {
    HubSocket? connection;
    StreamIterator<Object?>? incoming;
    try {
      _show(SessionPhase.connecting);
      final credentials = await storage.read();
      if (generation != _generation) return;
      if (credentials == null) {
        _show(SessionPhase.unconfigured, clear: true);
        return;
      }
      if (!(credentials.expiresAt?.isAfter(chat.clock()) ?? false)) {
        _show(SessionPhase.credentialsRequired);
        return;
      }
      if (_active != null && !_active!.sameDevice(credentials)) {
        _credentialEpoch++;
        _show(SessionPhase.connecting, clear: true);
      }
      _active = credentials;
      connection = await chat.connect(credentials);
      if (_ended || generation != _generation) return;
      _socket = connection;
      incoming = StreamIterator(connection.events);
      final ready = await _ready(incoming);
      if (generation != _generation) return;
      _readyAt = chat.clock();
      _scheduleRotation(credentials, generation);
      _renewedAfterDenial = false;
      _frames.add(ready);
      _show(SessionPhase.online);
      while (await incoming.moveNext() && generation == _generation) {
        final payload = chat
            .decodeFrame(incoming.current, operator: operator)
            .payload;
        if (payload is JobNotice) {
          _notices[payload.jobId] = payload;
          _closedJobs.add(payload.jobId);
          if (_closedJobs.length > 128) _closedJobs.remove(_closedJobs.first);
          if (_notices.length > 64) _notices.remove(_notices.keys.first);
          notifyListeners();
        }
        if (payload is DevicePresenceSnapshot) {
          _state = SessionState(SessionPhase.online, devices: payload);
          notifyListeners();
        }
        _frames.add(payload);
      }
      if (generation != _generation) return;
      if (connection.closeCode == 1008) {
        if (await _recoverPairing(generation, credentials.token)) return;
        if (!(credentials.expiresAt?.isAfter(chat.clock()) ?? false)) {
          _show(SessionPhase.credentialsRequired);
          return;
        }
        if (_classifiedClose) {
          _show(SessionPhase.forbidden);
          return;
        }
        _classifiedClose = true;
      } else {
        _classifiedClose = false;
      }
      _schedule();
    } on HubFailure catch (error) {
      if (generation != _generation) return;
      switch (error.status) {
        case 401:
          if (!await _recoverPairing(generation, _active?.token)) {
            _show(SessionPhase.credentialsRequired);
          }
        case 403:
          _show(SessionPhase.forbidden);
        default:
          _schedule();
      }
    } on Object {
      if (generation == _generation) _schedule();
    } finally {
      if (identical(_socket, connection)) _socket = null;
      if (incoming != null) await incoming.cancel();
      if (connection != null) await connection.close();
    }
  }

  void _schedule() {
    final readyAt = _readyAt;
    if (readyAt != null &&
        chat.clock().difference(readyAt) >= const Duration(seconds: 30)) {
      _attempt = 0;
    }
    _readyAt = null;
    _show(SessionPhase.backoff, error: 'Connection interrupted');
    _retry = Timer(reconnectDelay(_attempt++, jitter()), _start);
  }

  Future<bool> _recoverPairing(int generation, String? rejected) async {
    final credentials = storage;
    if (credentials is! PairedCredentials || _renewedAfterDenial) return false;
    _renewedAfterDenial = true;
    try {
      final refreshed = await credentials.pairing.credentials(
        force: true,
        rejected: rejected,
      );
      if (generation != _generation) return true;
      if (refreshed == null) return false;
      _active = refreshed;
      reconnect();
      return true;
    } on HubFailure catch (error) {
      if (generation != _generation) return true;
      if (error.status == 403) {
        _show(SessionPhase.forbidden);
      } else {
        _renewedAfterDenial = false;
        _schedule();
      }
      return true;
    }
  }

  void _scheduleRotation(Credentials token, int generation) {
    final credentials = storage;
    final expiry = token.expiresAt;
    if (credentials is! PairedCredentials || expiry == null) return;
    final until =
        expiry.difference(chat.clock()) - const Duration(seconds: 150);
    _rotate?.cancel();
    _rotate = Timer(
      until > Duration.zero ? until : const Duration(seconds: 15),
      () async {
        if (generation != _generation) return;
        try {
          final current = await credentials.pairing.credentials();
          if (generation != _generation || current == null) return;
          if (!current.matches(token)) {
            _active = current;
            _renewedAfterDenial = false;
            reconnect();
          } else {
            _scheduleRotation(token, generation);
          }
        } on HubFailure catch (error) {
          if (generation != _generation) return;
          if (error.status == 403) {
            _invalidate();
            _show(SessionPhase.forbidden);
          } else {
            _scheduleRotation(token, generation);
          }
        }
      },
    );
  }

  Future<Map<String, Object?>?> cloudProvider() async {
    final transport = chat.transport;
    if (!operator || transport is! PrivateHubTransport) return null;
    final epoch = credentialEpoch;
    final view = await transport.cloudProvider(await auth());
    if (epoch != credentialEpoch) {
      throw const HubFailure(401, 'credentials_rotated');
    }
    fields(view, const {'provider', 'origin'});
    if (view['provider'] == 'off' && view['origin'] == null) return null;
    oneOf(const ['openai', 'anthropic'])(view['provider']);
    final uri = Uri.parse(text(1, 256)(view['origin']));
    require(
      uri.scheme == 'https' &&
          uri.host.isNotEmpty &&
          uri.userInfo.isEmpty &&
          uri.path.isEmpty &&
          !uri.hasQuery &&
          !uri.hasFragment,
    );
    return view;
  }

  Future<String> submitJob(Map<String, Object?> body) async {
    if (!operator) throw const HubFailure(0, 'operator_unavailable');
    final epoch = credentialEpoch;
    final result = await chat.transport.post(
      await authForOperation(const Duration(seconds: 120)),
      '/v1/jobs',
      body: body,
      limit: 4096,
    );
    if (epoch != credentialEpoch) {
      throw const HubFailure(401, 'credentials_rotated');
    }
    return id(decodeObject(result)['job_id']);
  }

  Future<Credentials?> refreshRejected(Credentials rejected) async {
    final credentials = storage;
    if (credentials is! PairedCredentials || _paused || _ended) return null;
    final epoch = _credentialEpoch;
    final refreshed = await credentials.pairing.credentials(
      force: true,
      rejected: rejected.token,
    );
    if (epoch != _credentialEpoch ||
        _paused ||
        _ended ||
        refreshed == null ||
        !refreshed.sameDevice(rejected)) {
      return null;
    }
    return refreshed;
  }

  Future<Credentials> authForOperation(Duration minimumLifetime) async {
    final current = await auth();
    final paired = storage;
    if (paired is PairedCredentials &&
        (current.expiresAt?.difference(chat.clock()) ?? Duration.zero) <
            minimumLifetime) {
      final refreshed = await paired.pairing.credentials(
        force: true,
        rejected: current.token,
      );
      if (refreshed != null) return refreshed;
    }
    return current;
  }

  Future<void> acknowledgeJob(String jobId) async {
    final epoch = credentialEpoch;
    await chat.transport.post(
      await auth(),
      '/v1/jobs/$jobId/ack',
      body: {'job_id': jobId},
      limit: 4096,
    );
    if (epoch == credentialEpoch) {
      _notices.remove(jobId);
      notifyListeners();
    }
  }

  void send(ChatRequest request, {Map<String, Object?>? release}) {
    final socket = _socket;
    if (!state.online || socket == null) throw const HubFailure(0, 'offline');
    chat.send(socket, request, release: release);
  }

  void pause() {
    _paused = true;
    _invalidate();
    _show(SessionPhase.paused);
  }

  void networkChanged() {
    if (!_paused && !_ended && _state.phase != SessionPhase.forbidden) {
      reconnect();
    }
  }

  void resume() {
    _paused = false;
    reconnect();
  }

  Future<void> logout() async {
    if (_saving) return;
    _saving = true;
    try {
      await storage.clear();
      _credentialEpoch++;
      _active = null;
      _invalidate();
      _show(SessionPhase.unconfigured, clear: true);
    } finally {
      _saving = false;
    }
  }

  @override
  void dispose() {
    _ended = true;
    _invalidate();
    unawaited(_frames.close());
    super.dispose();
  }
}
