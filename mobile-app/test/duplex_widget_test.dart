import 'package:ave_mobile/data/chat_repository.dart';
import 'package:ave_mobile/data/duplex_repository.dart';
import 'package:ave_mobile/data/hub_transport.dart';
import 'package:ave_mobile/features/duplex_controller.dart';
import 'package:ave_mobile/features/session_controller.dart';
import 'package:ave_mobile/ui/duplex_call.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fakes.dart';

void main() {
  testWidgets('live call is disabled offline and can retry permission denial', (
    tester,
  ) async {
    final session = SessionController(
      MemoryCredentials(credentials()),
      ChatRepository(TestTransport(), now, nonce),
    );
    var requested = 0;
    final controller = DuplexController(
      session,
      DuplexRepository(PrivateHubTransport(now, nonce), nonce),
      () async {
        requested++;
        return false;
      },
    );
    addTearDown(() {
      controller.dispose();
      session.dispose();
    });
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ListenableBuilder(
            listenable: Listenable.merge([session, controller]),
            builder: (_, _) => DuplexCall(
              controller: controller,
              online: session.state.online,
            ),
          ),
        ),
      ),
    );
    expect(
      tester
          .widget<TextButton>(find.widgetWithText(TextButton, 'Start'))
          .onPressed,
      isNull,
    );
    session.reconnect();
    await tester.pumpAndSettle();
    await tester.tap(find.text('Start'));
    await tester.pumpAndSettle();
    expect(find.text('Voice request or microphone denied'), findsOneWidget);
    await tester.tap(find.text('Retry'));
    await tester.pumpAndSettle();
    expect(requested, 2);
  });
}
