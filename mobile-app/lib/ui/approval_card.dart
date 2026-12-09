import 'dart:convert';

import 'package:flutter/material.dart';

import '../features/approval_controller.dart';
import '../models/client_wire.dart';

class ApprovalCard extends StatelessWidget {
  const ApprovalCard({required this.card, required this.controller, super.key});
  final ApprovalRequestCard card;
  final ApprovalController controller;

  @override
  Widget build(BuildContext context) {
    final id = card.approvalId;
    final pending = card.state == 'pending';
    final seconds = (controller.remaining(card).inMilliseconds / 1000).ceil();
    final retry = controller.attemptFor(id);
    final sending = controller.sending(id);
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              card.actionSummary,
              style: Theme.of(context).textTheme.titleMedium,
            ),
            Text('Target ${card.targetDeviceId}'),
            Text(
              card.details == null
                  ? 'High risk · preview'
                  : 'High risk · ${card.action}',
            ),
            if (card.details case final details?)
              ConstrainedBox(
                constraints: const BoxConstraints(maxHeight: 180),
                child: SingleChildScrollView(
                  child: SelectableText(
                    const JsonEncoder.withIndent('  ').convert({
                      'details': details,
                      'resources': card.resources,
                      'digest': card.actionSha256,
                    }),
                  ),
                ),
              ),
            Text(
              pending
                  ? (seconds == 0
                        ? 'Deadline reached'
                        : '${seconds}s remaining')
                  : card.state.toUpperCase(),
            ),
            Text('Expires ${card.expiresAt.toIso8601String()}'),
            if (controller.errorFor(id) case final error?) Text(error),
            if (pending)
              Wrap(
                spacing: 8,
                children: [
                  if (retry != null)
                    OutlinedButton(
                      onPressed: sending
                          ? null
                          : () => controller.decide(card, retry.decision),
                      child: Text('Retry ${retry.decision}'),
                    ),
                  if (retry == null) ...[
                    FilledButton(
                      onPressed: seconds == 0 || sending
                          ? null
                          : () => controller.decide(card, 'approve'),
                      child: const Text('Approve'),
                    ),
                    OutlinedButton(
                      onPressed: seconds == 0 || sending
                          ? null
                          : () => controller.decide(card, 'deny'),
                      child: const Text('Deny'),
                    ),
                  ],
                ],
              ),
          ],
        ),
      ),
    );
  }
}
