import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:ave_mobile/data/credentials.dart';
import 'package:ave_mobile/data/hub_transport.dart';
import 'package:ave_mobile/data/voice_repository.dart';
import 'package:ave_mobile/models/client_wire.dart';
import 'package:dio/dio.dart';

const deviceId = '12345678-1234-4123-8123-123456789abc';
const otherId = 'a2345678-1234-4123-8123-123456789abc';
const time = '2026-01-01T00:00:00Z';
DateTime now() => DateTime.parse(time);
String nonce() => otherId;

Credentials credentials([String signature = 'signature']) => Credentials(
  'https://hub.home.ts.net',
  'header.${base64Url.encode(utf8.encode(jsonEncode({'exp': 2000000000}))).replaceAll('=', '')}.$signature',
);

class MemoryCredentials implements SecureCredentials {
  MemoryCredentials(this.value);
  Credentials? value;
  bool failWrite = false;
  @override
  Future<Credentials?> read() async => value;
  @override
  Future<void> write(Credentials replacement) async {
    if (failWrite) throw StateError('write failed');
    value = replacement;
  }

  @override
  Future<void> clear() async => value = null;
}

class TestSocket implements HubSocket {
  final inbox = StreamController<Object?>();
  final sent = <String>[];
  bool closed = false;
  @override
  Stream<Object?> get events => inbox.stream;
  @override
  int? closeCode;
  @override
  void send(String frame) => sent.add(frame);
  @override
  Future<void> close() async {
    if (!closed) {
      closed = true;
      unawaited(inbox.close());
    }
  }

  void frame(String type, Map<String, Object?> payload) =>
      inbox.add(jsonEncode({'v': 1, 'type': type, 'payload': payload}));
}

class TestTransport implements HubTransport {
  final sockets = <TestSocket>[];
  final requests = <Map<String, Object?>>[];
  Future<String> Function(Map<String, Object?>)? respond;

  @override
  Future<HubSocket> connect(Credentials credentials) async {
    final socket = TestSocket();
    sockets.add(socket);
    socket.frame('ready', {'server_time': time, 'connection_id': deviceId});
    return socket;
  }

  @override
  Future<String> post(
    Credentials credentials,
    String path, {
    required Object body,
    String contentType = 'application/json',
    String? requestId,
    ProgressCallback? progress,
    CancelToken? cancel,
    int limit = 524288,
  }) async {
    requests.add({'path': path, 'body': body});
    progress?.call(10, 10);
    if (respond case final call?) return call(requests.last);
    throw const HubFailure(0, 'connection_failed');
  }
}

ApprovalRequestCard pendingCard() => ApprovalRequestCard.fromJson({
  'approval_id': deviceId,
  'job_id': otherId,
  'target_device_id': deviceId,
  'approver_device_id': otherId,
  'action_sha256': 'a' * 64,
  'action': 'preview.script',
  'action_summary': 'Simulate a script approval',
  'risk_tier': 'high',
  'created_at': time,
  'expires_at': '2026-01-01T00:01:00Z',
  'state': 'pending',
});

class TestMedia implements VoiceMedia {
  bool permitted = true;
  bool started = false;
  bool cancelled = false;
  @override
  Future<bool> permission() async => permitted;
  @override
  Future<void> start() async => started = true;
  @override
  Future<Uint8List> stop() async => pcmWave(Uint8List(32000));
  @override
  Future<void> cancel() async => cancelled = true;
  @override
  Future<void> play(String audio) async {}
  @override
  Future<void> dispose() async {}
}
