import 'package:flutter/material.dart';

import '../features/voice_controller.dart';
import '../models/client_state.dart';
import '../models/client_wire.dart';
import 'citation_card.dart';

class VoiceNoteBar extends StatefulWidget {
  const VoiceNoteBar({
    required this.controller,
    required this.online,
    required this.snapshot,
    super.key,
  });
  final VoiceController controller;
  final bool online;
  final DevicePresenceSnapshot? snapshot;

  @override
  State<VoiceNoteBar> createState() => _VoiceNoteBarState();
}

class _VoiceNoteBarState extends State<VoiceNoteBar> {
  bool spoken = true;
  int? _pointer;

  @override
  Widget build(BuildContext context) {
    final controller = widget.controller;
    final state = controller.state;
    final canRecord =
        widget.online &&
        {
          VoicePhase.idle,
          VoicePhase.ready,
          VoicePhase.failed,
        }.contains(state.phase);
    final holding =
        state.phase == VoicePhase.recording ||
        state.phase == VoicePhase.requestingPermission;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Wrap(
          crossAxisAlignment: WrapCrossAlignment.center,
          spacing: 8,
          children: [
            Semantics(
              button: true,
              enabled: canRecord || holding,
              onTap: holding
                  ? controller.release
                  : canRecord
                  ? () => controller.start(spoken: spoken)
                  : null,
              child: Listener(
                behavior: HitTestBehavior.opaque,
                onPointerDown: (event) {
                  if (_pointer == null && canRecord) {
                    _pointer = event.pointer;
                    controller.start(spoken: spoken);
                  }
                },
                onPointerUp: (event) {
                  if (_pointer == event.pointer) {
                    _pointer = null;
                    controller.release();
                  }
                },
                onPointerCancel: (event) {
                  if (_pointer == event.pointer) {
                    _pointer = null;
                    controller.cancel();
                  }
                },
                child: DecoratedBox(
                  decoration: BoxDecoration(
                    border: Border.all(
                      color: Theme.of(context).colorScheme.outline,
                    ),
                    borderRadius: BorderRadius.circular(24),
                  ),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(
                      vertical: 12,
                      horizontal: 16,
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Icon(
                          holding
                              ? Icons.stop_circle_outlined
                              : Icons.mic_none_outlined,
                        ),
                        const SizedBox(width: 8),
                        Text(holding ? 'Release to send' : 'Hold to record'),
                      ],
                    ),
                  ),
                ),
              ),
            ),
            FilterChip(
              label: const Text('Spoken reply'),
              selected: spoken,
              onSelected: holding
                  ? null
                  : (value) => setState(() => spoken = value),
            ),
            if (holding ||
                state.phase == VoicePhase.uploading ||
                state.phase == VoicePhase.processing)
              TextButton(
                onPressed: controller.cancel,
                child: const Text('Cancel'),
              ),
          ],
        ),
        if (state.phase == VoicePhase.uploading) ...[
          const Text('Uploading voice note'),
          LinearProgressIndicator(
            value: state.total > 0 ? state.sent / state.total : null,
          ),
        ],
        if (state.phase == VoicePhase.processing)
          const Text('Processing voice note…'),
        if (state.error case final message?) Text(message),
        if (state.phase == VoicePhase.failed && controller.canRetry)
          TextButton(
            onPressed: widget.online ? controller.retry : null,
            child: const Text('Retry upload'),
          ),
        if (state.response case final response?) ...[
          Text('You said: ${response.transcript}'),
          SelectableText(response.answer),
          if (response.ttsStatus == 'unavailable')
            const Text('Spoken reply unavailable'),
          if (response.audioWavB64 != null)
            TextButton.icon(
              onPressed: controller.play,
              icon: const Icon(Icons.play_arrow),
              label: const Text('Play reply'),
            ),
          for (final citation in response.citations)
            CitationCard(
              citation: citation,
              snapshot: widget.snapshot,
              online: widget.online,
            ),
        ],
      ],
    );
  }
}
