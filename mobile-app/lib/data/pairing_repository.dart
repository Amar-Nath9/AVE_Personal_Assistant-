import 'dart:math';

import 'package:flutter/services.dart';

import 'credentials.dart';
import 'hub_transport.dart';

Duration reconnectDelay(int attempt, double fraction) => Duration(
  milliseconds: (min(30, 1 << min(attempt, 5)) * 1000 * fraction).floor(),
);

final class PairingRepository {
  const PairingRepository();

  static const channel = MethodChannel('ave/pairing');

  Future<Credentials?> credentials({
    bool force = false,
    String? rejected,
  }) async {
    try {
      final result = await channel.invokeMapMethod<String, String>(
        'credentials',
        {'force': force, 'rejected': rejected},
      );
      if (result == null) return null;
      return Credentials(result['origin']!, result['token']!);
    } on MissingPluginException {
      return null;
    } on PlatformException catch (error) {
      throw HubFailure(int.tryParse(error.code) ?? 0, 'connection_failed');
    }
  }

  Future<void> pair(
    String origin,
    String bundle, {
    String role = 'client',
  }) async {
    await channel.invokeMethod<Object?>('pair', {
      'origin': origin,
      'bundle': bundle,
      'role': role,
    });
  }

  Future<void> clear() async {
    try {
      await channel.invokeMethod<void>('clear');
    } on MissingPluginException {
      // Only Android has a native pairing broker.
    }
  }

  Future<bool> alertsEnabled() async =>
      await channel.invokeMethod<bool>('alertsState') ?? false;

  Future<bool> alerts(bool enabled) async =>
      await channel.invokeMethod<bool>(
        enabled ? 'startAlerts' : 'stopAlerts',
      ) ??
      false;

  Future<String?> openApproval() =>
      channel.invokeMethod<String>('openApproval');
}

final class PairedCredentials implements SecureCredentials {
  const PairedCredentials(
    this.legacy, {
    this.pairing = const PairingRepository(),
  });

  final SecureCredentials legacy;
  final PairingRepository pairing;

  @override
  Future<Credentials?> read() async =>
      await pairing.credentials() ?? await legacy.read();

  @override
  Future<void> write(Credentials value) => legacy.write(value);

  @override
  Future<void> clear() async {
    await pairing.clear();
    await legacy.clear();
  }
}
