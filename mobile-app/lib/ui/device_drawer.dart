import 'package:flutter/material.dart';

import '../models/client_state.dart';

class DeviceDrawer extends StatelessWidget {
  const DeviceDrawer({
    required this.state,
    required this.settings,
    required this.preview,
    super.key,
  });
  final SessionState state;
  final VoidCallback settings;
  final Future<void> Function(String) preview;

  @override
  Widget build(BuildContext context) {
    final devices = state.devices?.devices ?? [];
    return Drawer(
      child: SafeArea(
        child: ListView(
          children: [
            const ListTile(
              title: Text('Devices'),
              leading: Icon(Icons.devices_outlined),
            ),
            if (!state.online && state.devices != null)
              ListTile(
                subtitle: Text(
                  'Last observed ${state.devices!.observedAt.toIso8601String()}',
                ),
              ),
            if (devices.isEmpty)
              ListTile(
                title: Text(
                  state.online && state.devices != null
                      ? 'No enrolled devices'
                      : 'Waiting for device status',
                ),
              ),
            for (final device in devices)
              ListTile(
                title: Text(device.name),
                subtitle: Text(
                  '${device.status.toUpperCase()}\n${device.deviceId}',
                ),
                trailing: state.online
                    ? PopupMenuButton<String>(
                        tooltip: 'Device actions',
                        onSelected: (_) async {
                          try {
                            await preview(device.deviceId);
                            if (context.mounted) Navigator.of(context).pop();
                          } on Object {
                            if (context.mounted) {
                              ScaffoldMessenger.of(context).showSnackBar(
                                const SnackBar(
                                  content: Text('Approval preview unavailable'),
                                ),
                              );
                            }
                          }
                        },
                        itemBuilder: (_) => const [
                          PopupMenuItem(
                            value: 'preview',
                            child: Text('Preview approval'),
                          ),
                        ],
                      )
                    : null,
              ),
            const Divider(),
            ListTile(
              leading: const Icon(Icons.settings_outlined),
              title: const Text('Connection settings'),
              onTap: () {
                Navigator.of(context).pop();
                settings();
              },
            ),
          ],
        ),
      ),
    );
  }
}
