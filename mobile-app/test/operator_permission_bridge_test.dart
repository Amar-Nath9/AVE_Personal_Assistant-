import 'package:ave_mobile/data/node_bridge.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('special Android permissions use explicit requests', () async {
    final messenger =
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    const methods = MethodChannel('dev.ave/node/methods.v1');
    final requests = <Object?>[];
    messenger.setMockMethodCallHandler(methods, (call) async {
      requests.add(call.arguments);
      return {
        'seq': 1,
        'state': 'stopped',
        'overlay': 'off',
        'grants': {
          'notifications': false,
          'accessibility': false,
          'tree': false,
        },
        'error': null,
      };
    });
    addTearDown(() => messenger.setMockMethodCallHandler(methods, null));
    const bridge = PlatformNodeBridge();
    final state = await bridge.requestCapability('notifications');
    await bridge.requestCapability('accessibility');
    expect(state.grants['notifications'], isFalse);
    expect(requests, ['notifications', 'accessibility']);
  });
}
