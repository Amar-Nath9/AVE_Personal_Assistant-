import 'dart:io';

import 'package:ave_mobile/models/client_wire.dart';
import 'package:ave_mobile/models/wire_codec.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('shared message argument examples match the Flutter approval codec', () {
    final raw = File(
      '../shared/contracts/operator_v2/examples.json',
    ).readAsStringSync();
    final examples =
        decodeObject('{"examples":$raw}')['examples'] as List<Object?>;
    for (final fixture in examples) {
      final entry = asObject(fixture);
      final value = asObject(entry['value']);
      final steps = value['allowed_steps'] as List<Object?>;
      for (final step in steps) {
        if (entry['valid'] == true) {
          expect(() => validateTool(asObject(step)), returnsNormally);
        } else {
          expect(() => validateTool(asObject(step)), throwsFormatException);
        }
      }
    }
  });
}
