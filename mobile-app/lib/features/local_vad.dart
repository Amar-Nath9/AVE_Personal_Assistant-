import 'dart:math';
import 'dart:typed_data';

/// Detect onset on 20 ms frames from the microphone's echo-cancelled PCM tap.
final class LocalVad {
  LocalVad({int Function()? clock}) : _clock = clock ?? _monotonicMilliseconds;

  static final Stopwatch _timer = Stopwatch()..start();
  static int _monotonicMilliseconds() => _timer.elapsedMilliseconds;
  final int Function() _clock;
  var _replyPeak = 0.0;
  var _replyExpires = 0;
  var _speaking = false;
  var _loud = 0;
  var _quiet = 0;

  bool get speaking => _speaking;

  void observeReply(Uint8List pcm) {
    if (pcm.length < 2 || pcm.length.isOdd) return;
    final data = ByteData.sublistView(pcm);
    var sum = 0;
    for (var i = 0; i < data.lengthInBytes; i += 2) {
      final sample = data.getInt16(i, Endian.little);
      sum += sample * sample;
    }
    final power = 2 * sum / pcm.length;
    final now = _clock();
    if (now >= _replyExpires || power >= _replyPeak) {
      _replyPeak = power;
      _replyExpires = now + 500;
    }
  }

  bool feed(Int16List frame) {
    if (frame.length != 320) throw ArgumentError('Expected 320 mono samples');
    var sum = 0;
    for (final sample in frame) {
      sum += sample * sample;
    }
    final power = sum / frame.length;
    final echoFloor = _clock() < _replyExpires ? 0.64 * _replyPeak : 0.0;
    if (_speaking) {
      _quiet = power < max(650 * 650, echoFloor) ? _quiet + 1 : 0;
      if (_quiet == 25) {
        _speaking = false;
        _loud = 0;
      }
      return false;
    }
    _loud = power >= max(900 * 900, echoFloor) ? _loud + 1 : 0;
    if (_loud < 5) return false;
    _speaking = true;
    _quiet = 0;
    return true;
  }
}
