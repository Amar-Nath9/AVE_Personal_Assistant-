import 'package:ave_mobile/data/pairing_repository.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('ave/pairing');

  test('expired access token is replaced through the native broker', () async {
    final calls = <String>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          calls.add(call.method);
          return {
            'origin': 'https://hub.example.ts.net',
            'token': 'fresh.payload.signature',
          };
        });
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, null);
    });
    final credentials = await const PairingRepository().credentials(
      force: true,
    );
    expect(credentials?.token, 'fresh.payload.signature');
    expect(calls, ['credentials']);
  });

  test(
    'alerts are opt-in and notification taps return the review reference',
    () async {
      final calls = <String>[];
      const approval = '00000000-0000-4000-8000-000000000001';
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, (call) async {
            calls.add(call.method);
            return switch (call.method) {
              'alertsState' => false,
              'startAlerts' => true,
              'openApproval' => approval,
              'stopAlerts' => false,
              _ => throw StateError('Unexpected call'),
            };
          });
      addTearDown(() {
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
            .setMockMethodCallHandler(channel, null);
      });
      const repository = PairingRepository();
      expect(await repository.alertsEnabled(), isFalse);
      expect(await repository.alerts(true), isTrue);
      expect(await repository.openApproval(), approval);
      expect(await repository.alerts(false), isFalse);
      expect(calls, [
        'alertsState',
        'startAlerts',
        'openApproval',
        'stopAlerts',
      ]);
    },
  );

  test('reconnect backs off and caps at thirty seconds', () {
    expect(reconnectDelay(0, 0.5), const Duration(milliseconds: 500));
    expect(reconnectDelay(100, 1), const Duration(seconds: 30));
  });
}
