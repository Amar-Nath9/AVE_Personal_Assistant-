import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:just_audio/just_audio.dart';
import 'package:path_provider/path_provider.dart';
import 'package:record/record.dart';

import '../models/client_wire.dart';
import 'credentials.dart';
import 'hub_transport.dart';

abstract interface class VoiceMedia {
  Future<bool> permission();
  Future<void> start();
  Future<Uint8List> stop();
  Future<void> cancel();
  Future<void> play(String audio);
  Future<void> dispose();
}

final class DeviceVoiceMedia implements VoiceMedia {
  final AudioRecorder _recorder = AudioRecorder();
  final AudioPlayer _player = AudioPlayer();
  File? _input;
  File? _reply;
  Directory? _directory;

  Future<Directory> _workspace() async {
    if (_directory case final existing?) return existing;
    final root = Directory('${(await getTemporaryDirectory()).path}/ave-voice');
    await root.create();
    // The app owns this dedicated cache directory.
    await for (final entry in root.list(followLinks: false)) {
      if (entry is File &&
          (entry.path.endsWith('.pcm') || entry.path.endsWith('.wav'))) {
        await entry.delete();
      }
    }
    return _directory = root;
  }

  @override
  Future<bool> permission() => _recorder.hasPermission();

  @override
  Future<void> start() async {
    final dir = await _workspace();
    final file = File('${dir.path}/note.pcm');
    _input = file;
    await _recorder.start(
      const RecordConfig(
        encoder: AudioEncoder.pcm16bits,
        sampleRate: 16000,
        numChannels: 1,
      ),
      path: file.path,
    );
  }

  @override
  Future<Uint8List> stop() async {
    final file = _input;
    try {
      await _recorder.stop();
      if (file == null || await file.length() > 960000) {
        throw const FormatException('Voice note too long');
      }
      return pcmWave(await file.readAsBytes());
    } finally {
      _input = null;
      if (file != null && await file.exists()) await file.delete();
    }
  }

  @override
  Future<void> cancel() async {
    try {
      await _recorder.cancel();
      await _player.stop();
    } finally {
      for (final file in [_input, _reply]) {
        if (file != null && await file.exists()) await file.delete();
      }
      _input = _reply = null;
    }
  }

  @override
  Future<void> play(String audio) async {
    await _player.stop();
    final dir = await _workspace();
    final file = File('${dir.path}/reply.wav');
    await file.writeAsBytes(base64Decode(audio));
    _reply = file;
    await _player.setFilePath(file.path);
    await _player.play();
  }

  @override
  Future<void> dispose() async {
    try {
      await cancel();
    } finally {
      await _recorder.dispose();
      await _player.dispose();
    }
  }
}

Uint8List pcmWave(Uint8List pcm) {
  if (pcm.length < 32000 || pcm.length > 960000 || pcm.length.isOdd) {
    throw const FormatException(
      'Hold to record between one and thirty seconds',
    );
  }
  final bytes = Uint8List(44 + pcm.length);
  final header = ByteData.sublistView(bytes);
  void tag(int offset, String text) =>
      bytes.setRange(offset, offset + 4, text.codeUnits);
  void word(int offset, int value) =>
      header.setUint16(offset, value, Endian.little);
  void size(int offset, int value) =>
      header.setUint32(offset, value, Endian.little);
  tag(0, 'RIFF');
  size(4, pcm.length + 36);
  tag(8, 'WAVE');
  tag(12, 'fmt ');
  size(16, 16);
  word(20, 1);
  word(22, 1);
  size(24, 16000);
  size(28, 32000);
  word(32, 2);
  word(34, 16);
  tag(36, 'data');
  size(40, pcm.length);
  return bytes..setRange(44, bytes.length, pcm);
}

class VoiceRepository {
  const VoiceRepository(this.transport, this.media);
  final HubTransport transport;
  final VoiceMedia media;

  Future<VoiceNoteResponse> upload(
    Credentials credentials,
    String id,
    Uint8List wave,
    bool spoken,
    ProgressCallback progress,
    CancelToken cancel,
  ) async {
    final raw = await transport.post(
      credentials,
      '/v1/client/voice?spoken_reply=$spoken',
      body: wave,
      contentType: 'audio/wav',
      requestId: id,
      progress: progress,
      cancel: cancel,
      limit: 2000000,
    );
    final response =
        WireModel.decode('VoiceNoteResponse', raw) as VoiceNoteResponse;
    if (response.requestId != id) {
      throw const FormatException('Mismatched voice receipt');
    }
    return response;
  }
}
