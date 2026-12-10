import 'package:flutter/services.dart';

import '../models/operator_v2.dart';

abstract interface class NodeBridge {
  Stream<NodeSnapshot> get snapshots;
  Future<NodeSnapshot> command(String method, [Object? args]);
  Future<void> configure(String origin, String token);
}

final class PlatformNodeBridge implements NodeBridge {
  const PlatformNodeBridge();

  static const _methods = MethodChannel('dev.ave/node/methods.v1');
  Future<NodeSnapshot> requestCapability(String capability) =>
      command('request', capability);

  static const _events = EventChannel('dev.ave/node/events.v1');

  @override
  Stream<NodeSnapshot> get snapshots =>
      _events.receiveBroadcastStream().map(NodeSnapshot.parse);

  @override
  Future<NodeSnapshot> command(String method, [Object? args]) async =>
      NodeSnapshot.parse(await _methods.invokeMethod<Object?>(method, args));

  @override
  Future<void> configure(String origin, String token) => _methods
      .invokeMethod<void>('configure', {'origin': origin, 'token': token});
}
