import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

class TreeBrowser extends StatefulWidget {
  const TreeBrowser({super.key});

  @override
  State<TreeBrowser> createState() => _TreeBrowserState();
}

class _TreeBrowserState extends State<TreeBrowser> {
  static const _channel = MethodChannel('dev.ave/node/methods.v1');
  final _path = ['root'];
  List<Map<String, Object?>> _entries = [];
  bool _busy = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final raw = await _channel.invokeMethod<String>(
        'browseFileTree',
        _path.last,
      );
      final items = jsonDecode(raw!) as List;
      if (items.length > 24) throw const FormatException('Too many entries');
      if (mounted) {
        setState(
          () => _entries = items
              .map((entry) => Map<String, Object?>.from(entry as Map))
              .toList(),
        );
      }
    } on Exception {
      if (mounted) setState(() => _error = 'This folder is unavailable.');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Allowed document tree')),
    body: ListView(
      children: [
        if (_busy) const LinearProgressIndicator(),
        if (_error case final error?) Text(error),
        if (_path.length > 1)
          ListTile(
            title: const Text('Parent folder'),
            onTap: _busy
                ? null
                : () {
                    _path.removeLast();
                    _load();
                  },
          ),
        for (final entry in _entries)
          ListTile(
            leading: Icon(
              entry['kind'] == 'directory'
                  ? Icons.folder
                  : Icons.description_outlined,
            ),
            title: Text(entry['name'] as String),
            onTap: !_busy && entry['kind'] == 'directory' && _path.length < 4
                ? () {
                    _path.add(entry['ref'] as String);
                    _load();
                  }
                : null,
          ),
      ],
    ),
  );
}
