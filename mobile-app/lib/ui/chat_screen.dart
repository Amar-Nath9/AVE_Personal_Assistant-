import '../data/node_bridge.dart';
import '../data/hub_transport.dart';
import 'browser_operator.dart';
import 'node_settings.dart';
import 'package:flutter/material.dart';
import 'package:uuid/uuid.dart';

import '../features/approval_controller.dart';
import '../features/chat_controller.dart';
import '../features/session_controller.dart';
import '../features/voice_controller.dart';
import '../models/client_state.dart';
import '../models/client_wire.dart';
import '../models/wire_codec.dart';
import 'approval_card.dart';
import 'approval_alert_settings.dart';
import 'citation_card.dart';
import 'device_drawer.dart';
import 'voice_note_bar.dart';
import 'duplex_call.dart';
import '../features/duplex_controller.dart';

class ChatScreen extends StatefulWidget {
  const ChatScreen({
    required this.session,
    required this.chat,
    required this.voice,
    required this.approvals,
    required this.settings,
    this.duplex,
    super.key,
  });
  final SessionController session;
  final ChatController chat;
  final VoiceController voice;
  final DuplexController? duplex;
  final ApprovalController approvals;
  final VoidCallback settings;

  @override
  State<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends State<ChatScreen> {
  final input = TextEditingController();

  Future<bool> confirm(String title, String message, String action) async =>
      await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: Text(title),
          content: SingleChildScrollView(child: Text(message)),
          actions: [
            TextButton(
              onPressed: () => Navigator.of(context).pop(false),
              child: const Text('Cancel'),
            ),
            FilledButton(
              onPressed: () => Navigator.of(context).pop(true),
              child: Text(action),
            ),
          ],
        ),
      ) ??
      false;

  void feedback(String message) {
    if (mounted) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text(message)));
    }
  }

  Future<void> submit() async {
    final query = input.text.trim();
    if (query.isEmpty) return;
    if (!query.startsWith('/job-submit ') && query.runes.length > 512) {
      feedback('Chat questions support up to 512 characters.');
      return;
    }
    final epoch = widget.session.credentialEpoch;
    try {
      if (query.startsWith('/job-submit ')) {
        final raw = query.substring('/job-submit '.length);
        final body = decodeObject(raw);
        fields(body, const {
          'request_id',
          'target_device_id',
          'intent',
          'allowed_steps',
        });
        id4(body['request_id']);
        id(body['target_device_id']);
        text(1, 512)(body['intent']);
        final steps = body['allowed_steps'];
        require(steps is List && steps.isNotEmpty && steps.length <= 8);
        for (final step in steps! as List) {
          validateTool(asObject(step));
        }
        if (!await confirm('Submit detached job?', raw, 'Submit') ||
            !mounted ||
            epoch != widget.session.credentialEpoch) {
          return;
        }
        final identifier = await widget.session.submitJob(body);
        feedback('Job queued: $identifier');
      } else {
        Map<String, Object?>? release;
        if (widget.session.operator &&
            RegExp(r'^/cloud (compare|synthesize) ').hasMatch(query)) {
          final provider = await widget.session.cloudProvider();
          if (!mounted || epoch != widget.session.credentialEpoch) return;
          if (provider != null) {
            final share = await confirm(
              'Release these passages?',
              "${provider['provider']} · ${provider['origin']}\n\n$query",
              'Release for this turn',
            );
            if (!mounted || epoch != widget.session.credentialEpoch) return;
            if (share) release = provider;
          }
        }
        widget.chat.ask(query, release: release);
      }
      if (mounted && input.text.trim() == query) input.clear();
    } on Object {
      feedback('The hub could not accept the request');
    }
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
          IconButton(
            tooltip: 'Read desktop browser',
            icon: const Icon(Icons.web_asset),
            onPressed: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) => BrowserOperator(
                  devices: devices
                      .where(
                        (device) =>
                            device.status == 'online' && device.os != 'android',
                      )
                      .toList(),
                  credentials: widget.session.storage,
                  transport: PrivateHubTransport(DateTime.now, const Uuid().v4),
                ),
              ),
            ),
          ),
          IconButton(
            tooltip: 'Background approval alerts',
            icon: const Icon(Icons.notifications_outlined),
            onPressed: () => showApprovalAlertSettings(context),
          ),
          IconButton(
            tooltip: 'Android node settings',
            icon: const Icon(Icons.devices_other),
            onPressed: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) =>
                    NodeSettings(bridge: const PlatformNodeBridge()),
              ),
            ),
          ),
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
                      for (final notice in widget.session.notices)
                        ListTile(
                          key: ValueKey(notice.jobId),
                          title: Text('Job ${notice.state}'),
                          subtitle: Text(notice.error ?? notice.jobId),
                          trailing: TextButton(
                            onPressed: () async {
                              try {
                                await widget.session.acknowledgeJob(
                                  notice.jobId,
                                );
                              } on Object {
                                feedback(
                                  'Could not acknowledge job. Try again.',
                                );
                              }
                            },
                            child: const Text('Dismiss'),
                          ),
                        ),
                      for (final card in widget.approvals.cards.where(
                        (card) => !widget.session.closedJob(card.jobId),
                      ))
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
                      if (widget.duplex case final duplex?)
                        DuplexCall(controller: duplex, online: session.online),
                      VoiceNoteBar(
                        controller: widget.voice,
                        online:
                            session.online && !(widget.duplex?.active ?? false),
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
                          maxLength: 32800,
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
