import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

class ClipboardSettings extends StatefulWidget {
  const ClipboardSettings({super.key});

  @override
  State<ClipboardSettings> createState() => _ClipboardSettingsState();
}

class _ClipboardSettingsState extends State<ClipboardSettings> {
  static const _channel = MethodChannel('dev.ave/node/methods.v1');
  final _fields = {
    for (final key in ['key_id', 'src', 'dst', 'key', 'phrase'])
      key: TextEditingController(),
  };
  String? _preview;
  String? _status;
  bool _busy = false;

  Future<void> _run(String action) async {
    setState(() {
      _busy = true;
      _status = null;
    });
    try {
      final result = await _channel.invokeMethod<Object?>(
        action,
        action == 'configureClipboard'
            ? _fields.map((key, field) => MapEntry(key, field.text.trim()))
            : null,
      );
      if (!mounted) return;
      setState(() {
        if (action == 'configureClipboard') _fields['key']!.clear();
        _preview = action == 'previewClipboard' ? result as String? : null;
        _status = switch (action) {
          'configureClipboard' => 'Pair active for this app session.',
          'shareClipboard' => 'Phrase shared for 30 seconds.',
          'acceptClipboard' => 'Phrase copied.',
          _ => _preview == null ? 'No eligible phrase is waiting.' : null,
        };
      });
    } on Exception {
      if (mounted) {
        setState(() {
          _preview = null;
          _status = 'Clipboard action unavailable.';
        });
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  void dispose() {
    for (final field in _fields.values) {
      field.dispose();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    const labels = {
      'key_id': 'Directional key ID',
      'src': 'Source device ID',
      'dst': 'Destination device ID',
      'key': 'Pair key (URL-safe Base64)',
      'phrase': 'Pre-approved phrase',
    };
    return Scaffold(
      appBar: AppBar(title: const Text('Clipboard pairing')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          for (final entry in _fields.entries)
            TextField(
              controller: entry.value,
              obscureText: entry.key == 'key',
              autocorrect: false,
              enableSuggestions: false,
              decoration: InputDecoration(labelText: labels[entry.key]),
            ),
          FilledButton(
            onPressed: _busy ? null : () => _run('configureClipboard'),
            child: const Text('Activate pair'),
          ),
          OutlinedButton(
            onPressed: _busy ? null : () => _run('shareClipboard'),
            child: const Text('Share approved phrase'),
          ),
          OutlinedButton(
            onPressed: _busy ? null : () => _run('previewClipboard'),
            child: const Text('Check for phrase'),
          ),
          if (_preview case final phrase?)
            FilledButton(
              onPressed: _busy ? null : () => _run('acceptClipboard'),
              child: Text('Copy “$phrase”'),
            ),
          if (_status case final status?) Text(status),
        ],
      ),
    );
  }
}
