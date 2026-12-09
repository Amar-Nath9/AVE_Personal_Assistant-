import 'package:ave_mobile/data/chat_repository.dart';
import 'package:ave_mobile/data/voice_repository.dart';
import 'package:ave_mobile/features/session_controller.dart';
import 'package:ave_mobile/features/voice_controller.dart';
import 'package:ave_mobile/ui/voice_note_bar.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fakes.dart';

void main() {
  testWidgets(
    'microphone permission denial is visible and never starts recording',
    (tester) async {
      final transport = TestTransport();
      final media = TestMedia()..permitted = false;
      final session = SessionController(
        MemoryCredentials(credentials()),
        ChatRepository(transport, now, nonce),
      );
      final voice = VoiceController(
        session,
        VoiceRepository(transport, media),
        nonce,
      );
      addTearDown(() {
        voice.dispose();
        session.dispose();
      });
      session.reconnect();
      await tester.pump();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: ListenableBuilder(
              listenable: voice,
              builder: (_, _) =>
                  VoiceNoteBar(controller: voice, online: true, snapshot: null),
            ),
          ),
        ),
      );
      await voice.start(spoken: false);
      await tester.pump();
      expect(find.text('Microphone permission denied'), findsOneWidget);
      expect(media.started, isFalse);
    },
  );
}
