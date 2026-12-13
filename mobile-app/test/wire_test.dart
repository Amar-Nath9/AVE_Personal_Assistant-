import 'dart:convert';
import 'dart:io';

import 'package:ave_mobile/models/client_wire.dart';
import 'package:ave_mobile/models/wire_codec.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('negotiated operator fixtures preserve legacy frame rejection', () {
    final path = File('../shared/contracts/operator_v1/examples.json');
    final fixture = decodeObject(path.readAsStringSync());
    for (final name in ['RealApprovalFrame', 'JobTerminalFrame']) {
      final input = asObject(fixture[name]);
      expect(() => ClientWsFrame.fromJson(input), throwsFormatException);
      expect(ClientWsFrame.fromJson(input, operator: true).toJson(), input);
    }
  });
  final root = Directory('../shared/contracts/client_v1');
  final cases =
      jsonDecode(File('${root.path}/examples.json').readAsStringSync()) as List;
  final schema =
      jsonDecode(File('${root.path}/schema.json').readAsStringSync()) as Map;
  for (final example in cases.cast<Map>()) {
    final name = example['model'] as String;
    final raw = example['raw'] as String;
    test('$name valid=${example['valid']} ${cases.indexOf(example)}', () {
      expect((schema[r'$defs'] as Map).containsKey(name), isTrue);
      if (example['valid'] == true) {
        expect(WireModel.decode(name, raw).toJson(), jsonDecode(raw));
      } else {
        expect(() => WireModel.decode(name, raw), throwsFormatException);
      }
    });
  }
}
