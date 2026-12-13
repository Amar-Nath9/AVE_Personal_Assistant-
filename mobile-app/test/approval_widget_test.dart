import 'dart:convert';

import 'package:ave_mobile/data/approval_repository.dart';
import 'package:ave_mobile/data/chat_repository.dart';
import 'package:ave_mobile/features/approval_controller.dart';
import 'package:ave_mobile/features/session_controller.dart';
import 'package:ave_mobile/ui/approval_card.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fakes.dart';

void main() {
  for (final decision in ['approve', 'deny']) {
    testWidgets('$decision submits once and settles the card', (tester) async {
      final transport = TestTransport();
      final session = SessionController(
        MemoryCredentials(credentials()),
        ChatRepository(transport, now, nonce),
      );
      final controller = ApprovalController(
        session,
        ApprovalRepository(transport),
        nonce,
      );
      addTearDown(() {
        controller.dispose();
        session.dispose();
      });
      final card = pendingCard();
      transport.respond = (_) async => jsonEncode({
        'decision_id': otherId,
        'decided_at': time,
        'card': {
          ...card.toJson(),
          'state': decision == 'approve' ? 'approved' : 'denied',
        },
      });
      session.reconnect();
      await tester.pump();
      transport.sockets.single.frame('approval.card', card.toJson());
      await tester.pump();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: ListenableBuilder(
              listenable: controller,
              builder: (_, _) => ApprovalCard(
                card: controller.cards.single,
                controller: controller,
              ),
            ),
          ),
        ),
      );
      expect(find.textContaining('remaining'), findsOneWidget);
      await tester.tap(find.text(decision == 'approve' ? 'Approve' : 'Deny'));
      await tester.pump();
      expect(transport.requests, hasLength(1));
      expect(
        find.text(decision == 'approve' ? 'APPROVED' : 'DENIED'),
        findsOneWidget,
      );
      session.pause();
    });
  }

  testWidgets('60-second deadline disables both decisions', (tester) async {
    final transport = TestTransport();
    final session = SessionController(
      MemoryCredentials(credentials()),
      ChatRepository(transport, now, nonce),
    );
    var elapsed = Duration.zero;
    final controller = ApprovalController(
      session,
      ApprovalRepository(transport),
      nonce,
      elapsed: () => elapsed,
    );
    addTearDown(() {
      controller.dispose();
      session.dispose();
    });
    session.reconnect();
    await tester.pump();
    transport.sockets.single.frame('approval.card', pendingCard().toJson());
    await tester.pump();
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ListenableBuilder(
            listenable: controller,
            builder: (_, _) => ApprovalCard(
              card: controller.cards.single,
              controller: controller,
            ),
          ),
        ),
      ),
    );
    expect(find.text('60s remaining'), findsOneWidget);
    elapsed = const Duration(seconds: 60);
    await tester.pump(const Duration(milliseconds: 200));
    expect(find.text('Deadline reached'), findsOneWidget);
    expect(
      tester
          .widget<FilledButton>(find.widgetWithText(FilledButton, 'Approve'))
          .onPressed,
      isNull,
    );
    expect(
      tester
          .widget<OutlinedButton>(find.widgetWithText(OutlinedButton, 'Deny'))
          .onPressed,
      isNull,
    );
    expect(transport.requests, isEmpty);
    session.pause();
  });
}
