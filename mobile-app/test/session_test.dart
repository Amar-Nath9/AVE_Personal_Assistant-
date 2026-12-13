import 'package:ave_mobile/data/chat_repository.dart';
import 'package:ave_mobile/features/session_controller.dart';
import 'package:ave_mobile/models/client_state.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fakes.dart';

void main() {
  testWidgets('socket resumes once and closes on suspend', (tester) async {
    final transport = TestTransport();
    final session = SessionController(
      MemoryCredentials(credentials()),
      ChatRepository(transport, now, nonce),
      jitter: () => 0,
    );
    addTearDown(session.dispose);
    session.reconnect();
    await tester.pump();
    expect(session.state.phase, SessionPhase.online);
    session.pause();
    await tester.pump();
    expect(transport.sockets.single.closed, isTrue);
    expect(session.state.phase, SessionPhase.paused);
    session.resume();
    await tester.pump();
    expect(transport.sockets.length, 2);
    expect(session.state.phase, SessionPhase.online);
  });
}
