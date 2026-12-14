import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../data/pairing_repository.dart';

Future<void> showApprovalAlertSettings(BuildContext context) async {
  const repository = PairingRepository();
  try {
    final enabled = await repository.alertsEnabled();
    if (!context.mounted) return;
    final change = await showDialog<bool>(
      context: context,
      builder: (dialog) => AlertDialog(
        title: const Text('Background approval alerts'),
        content: Text(
          enabled
              ? 'AVE is listening for approvals while connected to Tailscale.'
              : 'Keep approval alerts active while AVE is in the background. '
                    'Tap an alert to unlock and review the request before it expires.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(dialog),
            child: const Text('Close'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(dialog, true),
            child: Text(enabled ? 'Turn off' : 'Turn on'),
          ),
        ],
      ),
    );
    if (change == true) await repository.alerts(!enabled);
  } on PlatformException catch (error) {
    if (context.mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(error.message ?? 'Approval alerts unavailable.'),
        ),
      );
    }
  }
}
