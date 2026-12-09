import 'dart:convert';

import 'package:ave_mobile/data/chat_repository.dart';
import 'package:ave_mobile/data/credentials.dart';
import 'package:ave_mobile/data/hub_transport.dart';
import 'package:ave_mobile/features/session_controller.dart';
import 'package:ave_mobile/models/client_wire.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fakes.dart';

void main() {
  test('bound origin rejects credentials, non-tailnet hosts and plaintext', () {
    for (final value in [
      'http://hub.home.ts.net',
      'https://www.example.com',
      'https://user@hub.home.ts.net',
      'https://hub.home.ts.net/audio',
      'https://hub.home.ts.net/?x=1',
    ]) {
      expect(() => Credentials.validateOrigin(value), throwsFormatException);
    }
    expect(Credentials.validateOrigin('https://hub.home.ts.net').path, '/');
  });

  test(
    'HTTP and chat frames mint fresh nonces without forwarding a login header',
    () async {
      var counter = 0;
      String next() => '${counter++}';
      final repository = ChatRepository(TestTransport(), now, next);
      final transport = PrivateHubTransport(now, next);
      final socket = TestSocket();
      repository.send(
        socket,
        ChatRequest.fromJson({'request_id': deviceId, 'query': 'notes'}),
      );
      repository.send(
        socket,
        ChatRequest.fromJson({'request_id': otherId, 'query': 'notes'}),
      );
      expect(
        socket.sent.map((raw) => (jsonDecode(raw) as Map)['payload']['nonce']),
        ['0', '1'],
      );
      final headers = transport.headers(credentials());
      expect(headers['X-Request-Nonce'], '2');
      expect(headers['X-Request-Timestamp'], '1767225600');
      expect(headers.containsKey('Tailscale-User-Login'), isFalse);
      await socket.close();
    },
  );

  test('failed credential commit preserves prior credentials', () async {
    final store = MemoryCredentials(credentials())..failWrite = true;
    final transport = TestTransport();
    final session = SessionController(
      store,
      ChatRepository(transport, now, nonce),
    );
    addTearDown(session.dispose);
    final previous = store.value;
    final replacement = credentials('replacement');
    await expectLater(
      session.provision(replacement.origin.toString(), replacement.token),
      throwsStateError,
    );
    expect(store.value, same(previous));
    expect(transport.sockets.single.closed, isTrue);
  });
}
