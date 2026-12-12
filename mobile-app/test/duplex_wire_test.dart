import 'dart:convert';
import 'dart:io';

import 'package:ave_mobile/models/duplex_wire.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('portability fixtures preserve strict JSON contracts', () {
    final fixtures =
        jsonDecode(
              File(
                '../shared/contracts/duplex_v1/examples.json',
              ).readAsStringSync(),
            )
            as Map<String, dynamic>;
    final valid = fixtures['valid'] as Map<String, dynamic>;
    for (final entry in valid.entries) {
      for (final example in entry.value as List) {
        expect(decodeDuplex(entry.key, jsonEncode(example)), example);
      }
    }
    for (final example in fixtures['invalid'] as List) {
      expect(
        () =>
            decodeDuplex(example['model'] as String, example['json'] as String),
        throwsFormatException,
      );
    }
  });
}
