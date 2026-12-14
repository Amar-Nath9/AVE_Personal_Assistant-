import 'package:flutter/material.dart';

import '../data/node_bridge.dart';
import '../features/session_controller.dart';
import 'node_settings.dart';

class ConnectionScreen extends StatefulWidget {
  const ConnectionScreen({
    required this.session,
    required this.onSaved,
    this.onCancel,
    this.reason,
    super.key,
  });
  final SessionController session;
  final VoidCallback onSaved;
  final VoidCallback? onCancel;
  final String? reason;

  @override
  State<ConnectionScreen> createState() => _ConnectionScreenState();
}

class _ConnectionScreenState extends State<ConnectionScreen> {
  final origin = TextEditingController();
  final token = TextEditingController();
  bool saving = false;
  String? error;

  Future<void> connect() async {
    setState(() {
      saving = true;
      error = null;
    });
    try {
      final address = origin.text.trim();
      final code = token.text.trim();
      if (code.startsWith("{")) {
        await widget.session.pair(address, code);
      } else {
        await widget.session.provision(address, code);
      }
      if (mounted) widget.onSaved();
    } on Object {
      if (mounted) {
        setState(
          () => error =
              'Check the hub address, pairing invitation, and Tailscale connection.',
        );
      }
    } finally {
      if (mounted) setState(() => saving = false);
    }
  }

  @override
  void dispose() {
    origin.dispose();
    token.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text('Connect to AVE'),
      actions: [
        IconButton(
          tooltip: 'Android node settings',
          onPressed: () => Navigator.of(context).push(
            MaterialPageRoute<void>(
              builder: (_) => const NodeSettings(bridge: PlatformNodeBridge()),
            ),
          ),
          icon: const Icon(Icons.devices_other),
        ),
      ],
      leading: widget.onCancel == null
          ? null
          : BackButton(onPressed: widget.onCancel),
    ),
    body: SafeArea(
      child: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 550),
          child: ListView(
            shrinkWrap: true,
            padding: const EdgeInsets.all(24),
            children: [
              if (widget.reason case final reason?)
                Padding(
                  padding: const EdgeInsets.only(bottom: 20),
                  child: Text(reason),
                ),
              TextField(
                controller: origin,
                keyboardType: TextInputType.url,
                autocorrect: false,
                decoration: const InputDecoration(
                  labelText: 'Tailscale HTTPS address',
                  hintText: 'https://hub.example.ts.net',
                ),
              ),
              const SizedBox(height: 16),
              TextField(
                controller: token,
                obscureText: true,
                enableSuggestions: false,
                autocorrect: false,
                decoration: const InputDecoration(
                  labelText: 'Pairing invitation or device token',
                ),
              ),
              if (error case final message?)
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 12),
                  child: Text(
                    message,
                    style: TextStyle(
                      color: Theme.of(context).colorScheme.error,
                    ),
                  ),
                ),
              const SizedBox(height: 24),
              FilledButton(
                onPressed: saving ? null : connect,
                child: Text(saving ? 'Connecting…' : 'Connect'),
              ),
              if (widget.onCancel != null)
                TextButton(
                  onPressed: saving
                      ? null
                      : () async {
                          await widget.session.logout();
                          if (mounted) widget.onSaved();
                        },
                  child: const Text('Remove saved credentials'),
                ),
            ],
          ),
        ),
      ),
    ),
  );
}
