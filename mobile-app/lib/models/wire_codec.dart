import 'dart:convert';
import 'dart:typed_data';

import 'package:unorm_dart/unorm_dart.dart' as unicode;

const errorCodes = [
  'unauthenticated',
  'forbidden',
  'replay',
  'invalid_body',
  'too_large',
  'unsupported_media',
  'busy',
  'unavailable',
  'filter_required',
  'limit_exceeded',
  'empty_transcript',
  'decision_conflict',
  'expired',
  'not_found',
  'interrupted',
];

void require(bool condition) {
  if (!condition) throw const FormatException('Invalid wire value');
}

Map<String, Object?> asObject(Object? value) {
  if (value is Map<String, Object?>) return value;
  throw const FormatException('Expected object');
}

Object? freeze(Object? value) {
  if (value is Map<String, Object?>) {
    return Map<String, Object?>.unmodifiable(
      value.map((key, field) => MapEntry(key, freeze(field))),
    );
  }
  if (value is List) return List<Object?>.unmodifiable(value.map(freeze));
  return value;
}

void fields(Map<String, Object?> value, Set<String> keys) =>
    require(value.length == keys.length && keys.every(value.containsKey));

T? Function(Object?) nullable<T>(T Function(Object?) check) =>
    (value) => value == null ? null : check(value);

T Function(Object?) object<T>(T Function(Map<String, Object?>) fromJson) =>
    (value) => fromJson(asObject(value));

List<T> Function(Object?) objects<T>(
  int limit,
  T Function(Map<String, Object?>) fromJson,
) => (value) {
  if (value is! List || value.length > limit) {
    throw const FormatException('Invalid array');
  }
  return List<T>.unmodifiable(value.map(object(fromJson)));
};

String Function(Object?) text(int min, int max) => (value) {
  if (value is! String) throw const FormatException('Expected string');
  final length = value.runes.length;
  require(length >= min && length <= max);
  for (final rune in value.runes) {
    require(rune < 0xd800 || rune > 0xdfff);
  }
  return value;
};

int Function(Object?) integer(int min, int max) => (value) {
  if (value is! int || value < min || value > max) {
    throw const FormatException('Invalid integer');
  }
  return value;
};

String Function(Object?) oneOf(List<String> options) => (value) {
  if (value is! String || !options.contains(value)) {
    throw const FormatException('Invalid enum');
  }
  return value;
};

String pattern(Object? value, RegExp re) {
  if (value is! String || re.firstMatch(value)?.group(0) != value) {
    throw const FormatException('Invalid string format');
  }
  return value;
}

final _uuid = RegExp(
  r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
);
final _uuid4 = RegExp(
  r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$',
);
final _hash = RegExp(r'^[0-9a-f]{64}$');
String id(Object? value) => pattern(value, _uuid);
String id4(Object? value) => pattern(value, _uuid4);
String hash(Object? value) => pattern(value, _hash);
final status = oneOf(['online', 'sleeping', 'offline']);

DateTime time(Object? value) {
  final input = pattern(
    value,
    RegExp(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$'),
  );
  final parsed = DateTime.parse(input);
  require(
    parsed.year >= 1 &&
        parsed.toIso8601String().substring(0, 19) == input.substring(0, 19),
  );
  return parsed;
}

int utf8Order(String a, String b) {
  final left = utf8.encode(a), right = utf8.encode(b);
  for (var i = 0; i < left.length && i < right.length; i++) {
    if (left[i] != right[i]) return left[i].compareTo(right[i]);
  }
  return left.length.compareTo(right.length);
}

String filePath(Object? value) {
  final path = text(1, 1024)(value);
  final parts = path.split('/');
  require(
    parts.length > 1 &&
        utf8.encode(path).length <= 1024 &&
        unicode.nfc(path) == path,
  );
  pattern(parts.first, RegExp(r'^[a-z][a-z0-9_-]{0,31}$'));
  final blocked = RegExp(r'[\\:<>|?*"\x00-\x1f\x7f-\x9f]');
  final reserved = RegExp(
    r'^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(\..*)?$',
    caseSensitive: false,
  );
  for (final segment in parts) {
    require(
      segment.isNotEmpty &&
          !segment.endsWith('.') &&
          !segment.endsWith(' ') &&
          !blocked.hasMatch(segment) &&
          !reserved.hasMatch(segment),
    );
  }
  return path;
}

void validateReplyWav(String audio) {
  final bytes = base64Decode(audio);
  require(
    base64Encode(bytes) == audio &&
        bytes.length > 44 &&
        bytes.length <= 1440044 &&
        bytes.length.isEven,
  );
  final view = ByteData.sublistView(bytes);
  String tag(int offset) =>
      String.fromCharCodes(bytes.sublist(offset, offset + 4));
  int u32(int offset) => view.getUint32(offset, Endian.little);
  int u16(int offset) => view.getUint16(offset, Endian.little);
  require(
    tag(0) == 'RIFF' &&
        tag(8) == 'WAVE' &&
        tag(12) == 'fmt ' &&
        tag(36) == 'data' &&
        u32(4) == bytes.length - 8 &&
        u32(40) == bytes.length - 44 &&
        u32(16) == 16 &&
        u16(20) == 1 &&
        u16(22) == 1 &&
        u32(24) == 24000 &&
        u32(28) == 48000 &&
        u16(32) == 2 &&
        u16(34) == 16,
  );
}

Map<String, Object?> decodeObject(String raw) {
  final scanner = _UniqueKeyScanner(raw);
  scanner.value(0);
  scanner.space();
  require(scanner.offset == raw.length);
  return asObject(jsonDecode(raw));
}

/// Walk the lexical JSON structure before jsonDecode can collapse duplicate keys.
class _UniqueKeyScanner {
  _UniqueKeyScanner(this.input);
  final String input;
  int offset = 0;
  static final _whitespace = RegExp(r'[ \t\r\n]*');
  static final _string = RegExp(
    r'"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"',
  );
  static final _scalar = RegExp(
    r'true|false|null|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?',
  );

  void space() => offset = _whitespace.matchAsPrefix(input, offset)!.end;

  bool take(String token) {
    space();
    if (!input.startsWith(token, offset)) return false;
    offset += token.length;
    return true;
  }

  String token(RegExp pattern) {
    space();
    final match = pattern.matchAsPrefix(input, offset);
    if (match == null) throw const FormatException('Invalid JSON token');
    offset = match.end;
    return match.group(0)!;
  }

  void value(int depth) {
    require(depth < 48);
    if (take('{')) {
      final keys = <String>{};
      if (take('}')) return;
      do {
        final key = jsonDecode(token(_string)) as String;
        require(keys.add(key) && take(':'));
        value(depth + 1);
      } while (take(','));
      require(take('}'));
    } else if (take('[')) {
      if (take(']')) return;
      do {
        value(depth + 1);
      } while (take(','));
      require(take(']'));
    } else {
      space();
      token(input.startsWith('"', offset) ? _string : _scalar);
    }
  }
}
