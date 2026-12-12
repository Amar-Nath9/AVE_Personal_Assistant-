import 'dart:typed_data';
import 'package:ave_mobile/features/local_vad.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('moderate room noise and brief clicks stay below onset', () {
    final vad = LocalVad();
    final background = Int16List.fromList(List.filled(320, 800));
    final click = Int16List.fromList(List.filled(320, 4100));
    for (var i = 0; i < 20; i++) {
      expect(vad.feed(background), false);
    }
    for (var i = 0; i < 4; i++) {
      expect(vad.feed(click), false);
    }
    expect(vad.feed(background), false);
  });
  test('reply echo does not trigger local mute, but louder speech does', () {
    var ms = 0;
    final vad = LocalVad(clock: () => ms);
    final reply = ByteData(480 * 2);
    for (var i = 0; i < 480; i++) {
      reply.setInt16(i * 2, 4000, Endian.little);
    }
    vad.observeReply(reply.buffer.asUint8List());
    final echo = Int16List.fromList(List.filled(320, 3000));
    final user = Int16List.fromList(List.filled(320, 5500));
    for (var i = 0; i < 6; i++) {
      ms += 20;
      expect(vad.feed(echo), false);
    }
    for (var i = 0; i < 4; i++) {
      ms += 20;
      expect(vad.feed(user), false);
    }
    expect(vad.feed(user), true);
  });
  test('speech onset needs five frames and rearms after silence', () {
    final vad = LocalVad();
    final quiet = Int16List(320);
    final speech = Int16List.fromList(List.filled(320, 3000));
    expect(vad.feed(quiet), false);
    for (var i = 0; i < 4; i++) {
      expect(vad.feed(speech), false);
    }
    expect(vad.feed(speech), true);
    expect(vad.feed(speech), false);
    for (var i = 0; i < 25; i++) {
      expect(vad.feed(quiet), false);
    }
    for (var i = 0; i < 4; i++) {
      expect(vad.feed(speech), false);
    }
    expect(vad.feed(speech), true);
  });
}
