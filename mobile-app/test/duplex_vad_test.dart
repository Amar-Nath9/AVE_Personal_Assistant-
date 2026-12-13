import 'dart:typed_data';
import 'package:ave_mobile/features/local_vad.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('moderate room noise and brief clicks stay below onset', () {
    final vad = LocalVad();
    final background = Int16List.fromList(List.filled(320, 1000));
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
    for (var i = 0; i < 7; i++) {
      ms += 20;
      expect(vad.feed(user), false);
    }
    expect(vad.feed(user), true);
  });
  test('rejects an amplified delayed copy of the reply waveform', () {
    final vad = LocalVad(clock: () => 0);
    final samples = List.generate(
      40,
      (i) => ((i * 19 + i * i) % 37 - 18) * 180,
    );
    final reply = ByteData(960);
    for (var i = 0; i < 480; i++) {
      reply.setInt16(i * 2, samples[i ~/ 12], Endian.little);
    }
    vad.observeReply(reply.buffer.asUint8List());
    vad.observeReply(Uint8List(960));
    final echo = Int16List.fromList(
      List.generate(320, (i) => samples[i ~/ 8] * 2),
    );
    final user = Int16List.fromList(
      List.generate(320, (i) => i ~/ 8 % 2 == 0 ? 4000 : -4000),
    );
    for (var i = 0; i < 8; i++) {
      expect(vad.feed(echo), false);
    }
    for (var i = 0; i < 7; i++) {
      expect(vad.feed(user), false);
    }
    expect(vad.feed(user), true);
  });
  test('speaker playback rejects quiet mic input for a sustained interval', () {
    final vad = LocalVad(clock: () => 0);
    final reply = ByteData(960);
    for (var i = 0; i < 480; i++) {
      reply.setInt16(i * 2, 1400, Endian.little);
    }
    vad.observeReply(reply.buffer.asUint8List());
    final background = Int16List.fromList(List.filled(320, 1500));
    for (var i = 0; i < 12; i++) {
      expect(vad.feed(background), false);
    }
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
