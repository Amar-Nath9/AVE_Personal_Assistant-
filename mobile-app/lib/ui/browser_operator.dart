import 'package:flutter/material.dart';
import 'package:uuid/uuid.dart';

import '../data/credentials.dart';
import '../data/hub_transport.dart';
import '../models/client_wire.dart';
import '../models/wire_codec.dart';

class BrowserOperator extends StatefulWidget {
  const BrowserOperator({
    required this.devices,
    required this.credentials,
    required this.transport,
    super.key,
  });

  final List<DeviceSummary> devices;
  final SecureCredentials credentials;
  final PrivateHubTransport transport;

  @override
  State<BrowserOperator> createState() => _BrowserOperatorState();
}

class _BrowserOperatorState extends State<BrowserOperator> {
  final _site = TextEditingController();
  final _page = TextEditingController();
  final _view = TextEditingController();
  String? _target;
  String? _result;
  bool _busy = false;

  Future<void> _read() async {
    setState(() {
      _busy = true;
      _result = null;
    });
    try {
      final credentials = await widget.credentials.read();
      if (credentials == null || _target == null) {
        throw const FormatException('Missing enrollment');
      }
      final site = _site.text.trim();
      final page = _page.text.trim();
      final view = _view.text.trim();
      alias(site);
      alias(page);
      alias(view);
      final job = await widget.transport.submitOperatorJob(credentials, {
        'request_id': const Uuid().v4(),
        'target_device_id': _target,
        'intent': '/run-listed',
        'allowed_steps': [
          {
            'tool': 'browser.navigate',
            'args': {'site': site, 'page': page},
          },
          {
            'tool': 'browser.extract',
            'args': {'site': site, 'view': view},
          },
        ],
      });
      for (var attempt = 0; mounted && attempt < 25; attempt++) {
        final status = await widget.transport.operatorGet(
          credentials,
          '/v1/jobs/$job',
        );
        switch (status['state']) {
          case 'completed':
            final output = await widget.transport.operatorGet(
              credentials,
              '/v1/jobs/$job/steps/1/output',
            );
            final data = asObject(output['data']);
            require(data['tool'] == 'browser.extract');
            final content = text(1, 2048)(data['text']);
            if (mounted) setState(() => _result = content);
            return;
          case 'failed' || 'cancelled':
            if (mounted) {
              setState(
                () => _result =
                    'Browser job ended: ${status['error'] ?? status['state']}',
              );
            }
            return;
          default:
            await Future<void>.delayed(const Duration(seconds: 1));
        }
      }
      if (mounted) {
        setState(() => _result = 'The job is still running. ID $job');
      }
    } on Exception {
      if (mounted) {
        setState(() => _result = 'The browser read could not be completed.');
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  void dispose() {
    _site.dispose();
    _page.dispose();
    _view.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Read desktop browser')),
    body: ListView(
      padding: const EdgeInsets.all(16),
      children: [
        DropdownButtonFormField<String>(
          initialValue: _target,
          decoration: const InputDecoration(
            labelText: 'Desktop execution node',
          ),
          items: [
            for (final device in widget.devices)
              DropdownMenuItem(
                value: device.deviceId,
                child: Text(device.name),
              ),
          ],
          onChanged: _busy ? null : (value) => setState(() => _target = value),
        ),
        TextField(
          controller: _site,
          decoration: const InputDecoration(labelText: 'Site alias'),
        ),
        TextField(
          controller: _page,
          decoration: const InputDecoration(labelText: 'Page alias'),
        ),
        TextField(
          controller: _view,
          decoration: const InputDecoration(labelText: 'Field alias'),
        ),
        FilledButton(
          onPressed: _busy || _target == null ? null : _read,
          child: Text(_busy ? 'Reading…' : 'Read field'),
        ),
        if (_result case final result?) SelectableText(result),
      ],
    ),
  );
}
