import 'dart:async';

import 'package:flutter/material.dart';

import '../data/node_bridge.dart';
import '../data/pairing_repository.dart';
import 'clipboard_settings.dart';
import 'tree_browser.dart';
import '../models/operator_v2.dart';

class NodeSettings extends StatefulWidget {
  const NodeSettings({super.key, required this.bridge});

  final NodeBridge bridge;

  @override
  State<NodeSettings> createState() => _NodeSettingsState();
}

class _NodeSettingsState extends State<NodeSettings>
    with WidgetsBindingObserver {
  final _origin = TextEditingController();
  final _token = TextEditingController();
  final _recipient = TextEditingController();
  final _number = TextEditingController();
  final _revision = TextEditingController();
  final _scopedPackage = TextEditingController();
  StreamSubscription<NodeSnapshot>? _subscription;
  NodeSnapshot? _snapshot;
  bool _busy = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _subscription = widget.bridge.snapshots.listen(
      _update,
      onError: (_) => _failed(),
    );
    unawaited(_command('state'));
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) unawaited(_command('state'));
  }

  void _update(NodeSnapshot next) {
    if (mounted && next.seq >= (_snapshot?.seq ?? 0)) {
      setState(() => _snapshot = next);
    }
  }

  void _failed() {
    if (mounted) setState(() => _error = 'Device node action unavailable.');
  }

  Future<void> _command(String method, [Object? arguments]) async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      if (method == 'configure') {
        if (_token.text.trim().startsWith('{')) {
          await const PairingRepository().pair(
            _origin.text.trim(),
            _token.text.trim(),
            role: 'node',
          );
        } else {
          await widget.bridge.configure(
            _origin.text.trim(),
            _token.text.trim(),
          );
        }
        _token.clear();
      }
      _update(
        await widget.bridge.command(
          method == 'configure' ? 'state' : method,
          arguments,
        ),
      );
    } on Exception {
      _failed();
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    unawaited(_subscription?.cancel());
    _origin.dispose();
    _token.dispose();
    _recipient.dispose();
    _number.dispose();
    _revision.dispose();
    _scopedPackage.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final state = _snapshot?.state ?? 'stopped';
    return Scaffold(
      appBar: AppBar(title: const Text('Android execution node')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          Text('Node state: ${_snapshot?.state ?? 'Loading'}'),
          TextField(
            controller: _origin,
            decoration: const InputDecoration(
              labelText: 'Private Hub HTTPS address',
            ),
          ),
          TextField(
            controller: _token,
            obscureText: true,
            enableSuggestions: false,
            autocorrect: false,
            decoration: const InputDecoration(
              labelText: 'Executor pairing invitation or token',
            ),
          ),
          if (_error != null) Text(_error!),
          ExpansionTile(
            title: const Text('Allow one draft recipient'),
            children: [
              TextField(
                controller: _recipient,
                decoration: const InputDecoration(
                  labelText: 'Hub recipient alias',
                ),
              ),
              TextField(
                controller: _number,
                keyboardType: TextInputType.phone,
                decoration: const InputDecoration(
                  labelText: 'International phone number',
                ),
              ),
              TextField(
                controller: _revision,
                decoration: const InputDecoration(
                  labelText: 'Hub recipient revision hash',
                ),
              ),
              OutlinedButton(
                onPressed: _busy
                    ? null
                    : () => _command('configureDraft', {
                        'alias': _recipient.text.trim(),
                        'number': _number.text.trim(),
                        'revision': _revision.text.trim(),
                      }),
                child: const Text('Save allowed recipient'),
              ),
            ],
          ),
          FilledButton(
            onPressed: _busy ? null : () => _command('configure'),
            child: const Text('Save executor credentials'),
          ),
          Wrap(
            spacing: 8,
            children: [
              if (state == 'running' || state == 'starting')
                OutlinedButton(
                  onPressed: _busy ? null : () => _command('pause'),
                  child: const Text('Pause'),
                ),
              if (state != 'running' && state != 'starting')
                FilledButton(
                  onPressed: _busy
                      ? null
                      : () => _command(state == 'paused' ? 'resume' : 'start'),
                  child: Text(state == 'paused' ? 'Resume' : 'Start'),
                ),
              if (state != 'stopped')
                OutlinedButton(
                  onPressed: _busy ? null : () => _command('stop'),
                  child: const Text('Stop'),
                ),
            ],
          ),
          OutlinedButton(
            onPressed: _busy ? null : () => _command('request', 'overlay'),
            child: const Text('Enable floating dot'),
          ),
          Text('Floating dot: ${_snapshot?.overlay ?? 'off'}'),
          OutlinedButton(
            onPressed: _busy ? null : () => _command('request', 'contacts'),
            child: const Text('Allow selected contact lookup'),
          ),
          OutlinedButton(
            onPressed: _busy ? null : () => _command('selectTextDocument'),
            child: const Text('Allow one text document'),
          ),
          OutlinedButton(
            onPressed: _busy ? null : () => _command('selectFileTree'),
            child: const Text('Allow a directory tree'),
          ),
          OutlinedButton(
            onPressed: _snapshot?.grants['tree'] == true
                ? () => Navigator.of(context).push(
                    MaterialPageRoute<void>(
                      builder: (_) => const TreeBrowser(),
                    ),
                  )
                : null,
            child: const Text('Browse allowed folder'),
          ),
          ExpansionTile(
            title: const Text('Notification and accessibility access'),
            children: [
              TextField(
                controller: _scopedPackage,
                decoration: const InputDecoration(
                  labelText: 'Allowed Android package',
                ),
              ),
              for (final kind in ['notifications', 'accessibility']) ...[
                OutlinedButton(
                  onPressed: _busy
                      ? null
                      : () => _command('configureAppScope', {
                          'kind': kind,
                          'package': _scopedPackage.text.trim(),
                        }),
                  child: Text('Save package for $kind'),
                ),
                OutlinedButton(
                  onPressed: _busy ? null : () => _command('request', kind),
                  child: Text('Open $kind settings'),
                ),
              ],
            ],
          ),
          OutlinedButton(
            onPressed: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) => const ClipboardSettings(),
              ),
            ),
            child: const Text('Clipboard pairing'),
          ),
        ],
      ),
    );
  }
}
