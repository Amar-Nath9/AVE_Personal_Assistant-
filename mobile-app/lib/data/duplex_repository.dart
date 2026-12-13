import 'dart:convert';

import '../models/duplex_wire.dart';
import 'credentials.dart';
import 'hub_transport.dart';

class DuplexRepository {
  const DuplexRepository(this.transport, this.requestId);

  final PrivateHubTransport transport;
  final NonceSource requestId;
  static const sessions = '/v1/client/duplex/sessions';

  Future<Map<String, Object?>> open(Credentials credentials) async {
    final raw = await transport.post(
      credentials,
      sessions,
      body: jsonEncode({'v': 1, 'request_id': requestId()}),
      limit: 8192,
    );
    final grant = decodeDuplex('VoiceGrant', raw);
    final uri = Uri.parse(grant['wss_url']! as String);
    final parts = credentials.origin.host.split('.');
    if (parts.length != 4 ||
        uri.host.split('.').skip(1).join('.') != parts.skip(1).join('.') ||
        !DateTime.parse(
          grant['join_expires_at']! as String,
        ).isAfter(transport.clock())) {
      throw const FormatException('Invalid private media admission');
    }
    return grant;
  }

  Future<Map<String, Object?>> draft(
    Credentials credentials,
    String id,
    String turn,
  ) => transport.operatorGet(credentials, '$sessions/$id/turns/$turn/draft');

  Future<void> release(
    Credentials credentials,
    String id,
    Map<String, Object?> body,
  ) async {
    await transport.post(
      credentials,
      '$sessions/$id/release',
      body: jsonEncode(body),
      limit: 2048,
    );
  }

  Future<void> close(Credentials credentials, String id) =>
      transport.closeDuplex(credentials, '$sessions/$id');
}
