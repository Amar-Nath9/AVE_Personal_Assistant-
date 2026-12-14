import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import '../models/wire_codec.dart';

final class Credentials {
  Credentials(String origin, this.token) : origin = validateOrigin(origin) {
    if (!RegExp(
      r'^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$',
    ).hasMatch(token)) {
      throw const FormatException('Enter an enrolled device token');
    }
  }

  final Uri origin;
  final String token;

  String? get deviceId {
    try {
      final raw = utf8.decode(
        base64Url.decode(base64Url.normalize(token.split('.')[1])),
      );
      final value = decodeObject(raw)['sub'];
      return value is String ? value : null;
    } on FormatException {
      return null;
    }
  }

  bool sameDevice(Credentials other) =>
      matches(other) ||
      (origin == other.origin &&
          deviceId != null &&
          deviceId == other.deviceId);

  DateTime? get expiresAt {
    try {
      final claims = decodeObject(
        utf8.decode(base64Url.decode(base64Url.normalize(token.split('.')[1]))),
      );
      final exp = claims['exp'];
      if (exp is int) {
        return DateTime.fromMillisecondsSinceEpoch(exp * 1000, isUtc: true);
      }
    } on FormatException {
      return null;
    }
    return null;
  }

  static Uri validateOrigin(String value) {
    final uri = Uri.tryParse(value);
    if (uri == null ||
        uri.scheme != 'https' ||
        !uri.host.endsWith('.ts.net') ||
        uri.host.length <= '.ts.net'.length ||
        uri.userInfo.isNotEmpty ||
        uri.authority.contains('@') ||
        (uri.path.isNotEmpty && uri.path != '/') ||
        uri.hasQuery ||
        uri.hasFragment) {
      throw const FormatException('Enter a private Tailscale HTTPS origin');
    }
    return uri.replace(path: '/');
  }

  bool matches(Credentials other) =>
      origin == other.origin && token == other.token;
}

abstract interface class SecureCredentials {
  Future<Credentials?> read();
  Future<void> write(Credentials value);
  Future<void> clear();
}

final class PlatformCredentials implements SecureCredentials {
  const PlatformCredentials(this.storage);

  final FlutterSecureStorage storage;
  static const key = 'ave.connection.v1';

  @override
  Future<Credentials?> read() async {
    final raw = await storage.read(key: key);
    if (raw == null) return null;
    final entry = decodeObject(raw);
    fields(entry, const {'v', 'origin', 'token'});
    integer(1, 1)(entry['v']);
    return Credentials(
      text(1, 1024)(entry['origin']),
      text(1, 4096)(entry['token']),
    );
  }

  @override
  Future<void> write(Credentials value) => storage.write(
    key: key,
    value: jsonEncode({
      'v': 1,
      'origin': value.origin.toString(),
      'token': value.token,
    }),
  );

  @override
  Future<void> clear() => storage.delete(key: key);
}
