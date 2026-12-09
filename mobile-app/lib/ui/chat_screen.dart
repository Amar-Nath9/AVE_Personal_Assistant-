import 'package:flutter/material.dart';

import '../features/approval_controller.dart';
import '../features/chat_controller.dart';
import '../features/session_controller.dart';
import '../features/voice_controller.dart';
import '../models/client_state.dart';
import 'approval_card.dart';
import 'citation_card.dart';
import 'device_drawer.dart';
import 'voice_note_bar.dart';

class ChatScreen extends StatefulWidget {
  const ChatScreen({
    required this.session,
    required this.chat,
    required this.voice,
    required this.approvals,
    required this.settings,
    super.key,
  });
  final SessionController session;
  final ChatController chat;
  final VoiceController voice;
  final ApprovalController approvals;
  final VoidCallback settings;

  @override
  State<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends State<ChatScreen> {
  final input = TextEditingController();

  void submit() {
    if (input.text.trim().isEmpty) return;
    widget.chat.ask(input.text);
    input.clear();
  }

  @override
  void dispose() {
    input.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final session = widget.session.state;
    final chat = widget.chat.state;
    final streaming = chat.phase == ChatPhase.streaming;
    final devices = session.devices?.devices ?? [];
    final active = devices.where((device) => device.status == 'online').length;
    return Scaffold(
      appBar: AppBar(
        title: const Text('AVE'),
        actions: [
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 12),
            child: Center(
              child: Text(
                session.online
                    ? '$active / ${devices.length} online'
                    : 'Hub offline',
              ),
            ),
          ),
        ],
      ),
      drawer: DeviceDrawer(
        state: session,
        settings: widget.settings,
        preview: widget.approvals.preview,
      ),
      body: SafeArea(
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 760),
            child: Column(
              children: [
                if (!session.online)
                  MaterialBanner(
                    content: Text(
                      session.phase == SessionPhase.connecting
                          ? 'Connecting to your hub…'
                          : session.error ?? 'Hub offline',
                    ),
                    actions: [
                      TextButton(
                        onPressed: widget.session.reconnect,
                        child: const Text('Reconnect'),
                      ),
                    ],
                  ),
                Expanded(
                  child: ListView(
                    padding: const EdgeInsets.fromLTRB(16, 16, 16, 8),
                    children: [
                      for (final card in widget.approvals.cards)
                        ApprovalCard(card: card, controller: widget.approvals),
                      if (chat.query.isNotEmpty)
                        Align(
                          alignment: Alignment.centerRight,
                          child: Card(
                            color: Theme.of(
                              context,
                            ).colorScheme.primaryContainer,
                            child: Padding(
                              padding: const EdgeInsets.all(14),
                              child: Text(chat.query),
                            ),
                          ),
                        ),
                      if (chat.text.isNotEmpty)
                        Padding(
                          padding: const EdgeInsets.symmetric(vertical: 12),
                          child: SelectableText(chat.text),
                        ),
                      if (streaming) const LinearProgressIndicator(),
                      if (chat.error case final error?)
                        Row(
                          children: [
                            Expanded(child: Text(error)),
                            TextButton(
                              onPressed: session.online
                                  ? widget.chat.retry
                                  : null,
                              child: const Text('Retry'),
                            ),
                          ],
                        ),
                      for (final citation in chat.citations)
                        CitationCard(
                          citation: citation,
                          snapshot: session.devices,
                          online: session.online,
                        ),
                      VoiceNoteBar(
                        controller: widget.voice,
                        online: session.online,
                        snapshot: session.devices,
                      ),
                    ],
                  ),
                ),
                const Divider(height: 1),
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 8, 8, 12),
                  child: Row(
                    children: [
                      Expanded(
                        child: TextField(
                          controller: input,
                          enabled: session.online && !streaming,
                          maxLength: 512,
                          buildCounter:
                              (
                                _, {
                                required currentLength,
                                required isFocused,
                                maxLength,
                              }) => null,
                          decoration: const InputDecoration(
                            hintText: 'Ask about your files',
                          ),
                          textInputAction: TextInputAction.send,
                          onSubmitted: (_) => submit(),
                        ),
                      ),
                      IconButton.filled(
                        onPressed: session.online && !streaming ? submit : null,
                        tooltip: 'Send',
                        icon: const Icon(Icons.arrow_upward),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
