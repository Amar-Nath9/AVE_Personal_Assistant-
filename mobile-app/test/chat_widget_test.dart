import 'dart:convert';
import 'dart:io';

import 'package:ave_mobile/data/chat_repository.dart';
import 'package:ave_mobile/features/chat_controller.dart';
import 'package:ave_mobile/features/session_controller.dart';
import 'package:ave_mobile/models/client_wire.dart';
import 'package:ave_mobile/ui/citation_card.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fakes.dart';

void main() {
  testWidgets('citation shows source, timestamps and last known presence', (
    tester,
  ) async {
    final rows =
        jsonDecode(
              File(
                '../shared/contracts/client_v1/examples.json',
              ).readAsStringSync(),
            )
            as List;
    final row = rows.cast<Map>().firstWhere(
      (row) => row['model'] == 'ChatCitation',
    );
    final citation =
        WireModel.decode('ChatCitation', row['raw'] as String) as ChatCitation;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: CitationCard(citation: citation, snapshot: null, online: false),
        ),
      ),
    );
    expect(find.text('SLEEPING · last known'), findsOneWidget);
    await tester.tap(find.text('docs/a.txt'));
    await tester.pumpAndSettle();
    expect(find.textContaining('File modified'), findsOneWidget);
    expect(find.textContaining('Published'), findsOneWidget);
    expect(find.textContaining(citation.deviceId), findsOneWidget);
  });

  testWidgets('ordered tokens preserve whitespace and disconnect interrupts', (
    tester,
  ) async {
    final transport = TestTransport();
    final session = SessionController(
      MemoryCredentials(credentials()),
      ChatRepository(transport, now, nonce),
    );
    final chat = ChatController(session, nonce);
    addTearDown(() {
      chat.dispose();
      session.dispose();
    });
    session.reconnect();
    await tester.pump();
    chat.ask('notes');
    final socket = transport.sockets.single;
    socket.frame('chat.chunk', {
      'request_id': otherId,
      'index': 0,
      'kind': 'token',
      'text': 'one ',
      'citations': [],
    });
    socket.frame('chat.chunk', {
      'request_id': otherId,
      'index': 1,
      'kind': 'token',
      'text': 'two',
      'citations': [],
    });
    await tester.pump();
    expect(chat.state.text, 'one two');
    session.pause();
    expect(chat.state.error, contains('Connection lost'));
  });
}
