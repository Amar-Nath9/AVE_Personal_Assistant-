import 'package:flutter/material.dart';

import '../features/duplex_controller.dart';

class DuplexCall extends StatelessWidget {
  const DuplexCall({required this.controller, required this.online, super.key});

  final DuplexController controller;
  final bool online;

  @override
  Widget build(BuildContext context) {
    final state = controller.state;
    final canStart =
        !controller.active &&
        {
          DuplexPhase.idle,
          DuplexPhase.failed,
          DuplexPhase.denied,
        }.contains(state.phase);
    final status = switch (state.phase) {
      DuplexPhase.idle => 'Live voice',
      DuplexPhase.connecting => 'Connecting live voice…',
      DuplexPhase.listening => 'Listening',
      DuplexPhase.thinking => 'Thinking',
      DuplexPhase.speaking => 'Speaking',
      DuplexPhase.interrupted => 'Interrupted · listening',
      DuplexPhase.denied => 'Voice request or microphone denied',
      DuplexPhase.failed => 'Live voice unavailable',
    };
    return ListTile(
      leading: const Icon(Icons.graphic_eq),
      title: Text(status),
      subtitle: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (controller.draftReady)
            OutlinedButton(
              onPressed: () async {
                try {
                  final draft = await controller.readDraft();
                  if (!context.mounted) return;
                  final confirmed = await showDialog<bool>(
                    context: context,
                    builder: (dialog) => AlertDialog(
                      title: const Text('Review proposed job'),
                      content: SingleChildScrollView(
                        child: Text(
                          "Device: ${draft['target_device_id']}\n\n${draft['allowed_steps']}",
                        ),
                      ),
                      actions: [
                        TextButton(
                          onPressed: () => Navigator.pop(dialog, false),
                          child: const Text('Cancel'),
                        ),
                        FilledButton(
                          onPressed: () => Navigator.pop(dialog, true),
                          child: const Text('Submit job'),
                        ),
                      ],
                    ),
                  );
                  if (confirmed == true && context.mounted) {
                    await controller.submitDraft(draft);
                  }
                } on Object {
                  if (context.mounted) {
                    ScaffoldMessenger.of(context).showSnackBar(
                      const SnackBar(
                        content: Text(
                          'The draft expired or could not be submitted',
                        ),
                      ),
                    );
                  }
                }
              },
              child: const Text('Review proposed job'),
            ),
          if (state.transcript.isNotEmpty) Text(state.transcript),
          if (controller.releaseOffer case final offer?)
            OutlinedButton(
              child: const Text('Review cloud release'),
              onPressed: () async {
                final approved = await showDialog<bool>(
                  context: context,
                  builder: (dialog) => AlertDialog(
                    title: const Text('Release these passages for this turn?'),
                    content: SingleChildScrollView(
                      child: Text(
                        "${offer['provider']} · ${offer['origin']}\n\n"
                        "${(offer['passages']! as List).join('\n\n')}",
                      ),
                    ),
                    actions: [
                      TextButton(
                        onPressed: () => Navigator.pop(dialog, false),
                        child: const Text('Keep local'),
                      ),
                      FilledButton(
                        onPressed: () => Navigator.pop(dialog, true),
                        child: const Text('Release'),
                      ),
                    ],
                  ),
                );
                if (approved == true &&
                    context.mounted &&
                    identical(controller.releaseOffer, offer)) {
                  try {
                    await controller.release();
                  } on Object {
                    if (context.mounted) {
                      ScaffoldMessenger.of(context).showSnackBar(
                        const SnackBar(
                          content: Text('Cloud release expired or was denied'),
                        ),
                      );
                    }
                  }
                }
              },
            ),
        ],
      ),
      trailing: TextButton(
        onPressed: canStart
            ? (online ? controller.start : null)
            : controller.stop,
        child: Text(
          canStart
              ? (state.phase == DuplexPhase.idle ? 'Start' : 'Retry')
              : 'Stop',
        ),
      ),
    );
  }
}
