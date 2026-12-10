import 'package:ave_mobile/data/node_bridge.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('reads denied overlay state without starting the executor', () async {
    final calls = <String>[];
    const channel = MethodChannel('dev.ave/node/methods.v1');
    final messenger =
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(channel, (call) async {
      calls.add(call.method);
      return {
        'seq': 1,
        'state': 'stopped',
        'overlay': 'needs_grant',
        'grants': <String, bool>{},
        'error': null,
      };
    });
    addTearDown(() => messenger.setMockMethodCallHandler(channel, null));
    final snapshot = await const PlatformNodeBridge().command('state');
    expect(snapshot.overlay, 'needs_grant');
    expect(snapshot.state, 'stopped');
    expect(calls, ['state']);
  });
}
