import 'package:ave_mobile/models/client_state.dart';
import 'package:ave_mobile/models/client_wire.dart';
import 'package:ave_mobile/ui/device_drawer.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fakes.dart';

void main() {
  testWidgets('drawer renders live states and stale observation', (
    tester,
  ) async {
    final snapshot = DevicePresenceSnapshot.fromJson({
      'observed_at': time,
      'devices': [
        {
          'name': 'Laptop',
          'device_id': deviceId,
          'os': 'windows',
          'status': 'sleeping',
          'last_seen_at': null,
        },
        {
          'name': 'Node',
          'device_id': otherId,
          'os': 'linux',
          'status': 'offline',
          'last_seen_at': null,
        },
      ],
    });
    await tester.pumpWidget(
      MaterialApp(
        home: DeviceDrawer(
          state: SessionState(SessionPhase.backoff, devices: snapshot),
          settings: () {},
          preview: (_) async {},
        ),
      ),
    );
    expect(find.textContaining('SLEEPING'), findsOneWidget);
    expect(find.textContaining('OFFLINE'), findsOneWidget);
    expect(find.textContaining('Last observed'), findsOneWidget);
  });
}
