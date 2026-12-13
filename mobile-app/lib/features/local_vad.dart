import 'dart:collection';
import 'dart:math';
import 'dart:typed_data';

/// Detect onset on 20 ms frames from the microphone's echo-cancelled PCM tap.
final class LocalVad {
  LocalVad({int Function()? clock}) : _clock = clock ?? _monotonicMilliseconds;

  static final Stopwatch _timer = Stopwatch()..start();
  static int _monotonicMilliseconds() => _timer.elapsedMilliseconds;
  final int Function() _clock;
  final _reply = ListQueue<double>();
  var _replyPeak = 0.0;
  var _replyExpires = 0;
  var _speaking = false;
  var _loud = 0;
  var _quiet = 0;

  bool get speaking => _speaking;

  void observeReply(Uint8List pcm) {
    if (pcm.length < 2 || pcm.length.isOdd) return;
    final data = ByteData.sublistView(pcm);
    final now = _clock();
    if (now >= _replyExpires) _reply.clear();
    var sum = 0;
    var group = 0;
    for (var i = 0; i < data.lengthInBytes; i += 2) {
      final sample = data.getInt16(i, Endian.little);
      sum += sample * sample;
      group += sample;
      if (i % 24 == 22) {
        _reply.addLast(group / 12);
        if (_reply.length > 1000) _reply.removeFirst();
        group = 0;
      }
    }
    final power = 2 * sum / pcm.length;
    if (now >= _replyExpires || power >= _replyPeak) {
      _replyPeak = power;
      _replyExpires = now + 500;
    }
  }

  bool _matchesReply(Int16List frame) {
    const width = 40;
    if (_reply.length < width) return false;
    final mic = Float64List(width);
    for (var i = 0; i < frame.length; i++) {
      mic[i ~/ 8] += frame[i] / 8;
    }
    final mean = mic.reduce((a, b) => a + b) / width;
    var micPower = 0.0;
    for (var i = 0; i < width; i++) {
      mic[i] -= mean;
      micPower += mic[i] * mic[i];
    }
    if (micPower == 0) return false;
    final reply = _reply.toList(growable: false);
    for (var offset = 0; offset <= reply.length - width; offset += 2) {
      var sum = 0.0;
      var power = 0.0;
      var overlap = 0.0;
      for (var i = 0; i < width; i++) {
        final sample = reply[offset + i];
        sum += sample;
        power += sample * sample;
        overlap += mic[i] * sample;
      }
      power -= sum * sum / width;
      if (power > 0 && overlap * overlap >= 0.55 * power * micPower) {
        return true;
      }
    }
    return false;
  }

  bool feed(Int16List frame) {
    if (frame.length != 320) throw ArgumentError('Expected 320 mono samples');
    var sum = 0;
    for (final sample in frame) {
      sum += sample * sample;
    }
    final power = sum / frame.length;
    final replyActive = _clock() < _replyExpires;
    final echoFloor = replyActive ? 0.64 * _replyPeak : 0.0;
    if (_speaking) {
      _quiet = power < max(650 * 650, echoFloor) ? _quiet + 1 : 0;
      if (_quiet == 25) {
        _speaking = false;
        _loud = 0;
      }
      return false;
    }
    final minimum = replyActive ? 1800 * 1800 : 1100 * 1100;
    final eligible =
        power >= max(minimum, echoFloor) &&
        !(replyActive && _matchesReply(frame));
    _loud = eligible ? _loud + 1 : 0;
    if (_loud < (replyActive ? 8 : 5)) return false;
    _speaking = true;
    _quiet = 0;
    return true;
  }
}
