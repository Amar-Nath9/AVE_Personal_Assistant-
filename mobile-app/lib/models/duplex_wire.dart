import 'dart:convert';

import 'wire_codec.dart';

Map<String, Object?> decodeDuplex(String model, String raw) {
  require(utf8.encode(raw).length <= (model == 'VoiceFrame' ? 4096 : 8192));
  final value = decodeObject(raw);
  if (model != 'VoiceRelease') require(integer(1, 1)(value['v']) == 1);
  switch (model) {
    case 'VoiceOpen':
      fields(value, {'v', 'request_id'});
      id4(value['request_id']);
    case 'VoiceGrant':
      fields(value, {
        'v',
        'session_id',
        'room',
        'wss_url',
        'token',
        'join_expires_at',
        'session_expires_at',
      });
      final sid = id4(value['session_id']);
      require(value['room'] == 'ave-v-$sid');
      pattern(
        value['wss_url'],
        RegExp(r'^wss://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net$'),
      );
      text(1, 2048)(value['token']);
      final join = time(value['join_expires_at']);
      final end = time(value['session_expires_at']);
      require(join.isUtc && end.isUtc && !join.isAfter(end));
    case 'VoiceRelease':
      fields(value, {'turn', 'digest', 'provider', 'origin'});
      id4(value['turn']);
      _release(value);
    case 'VoiceFrame':
      fields(value, {
        'v',
        'session_id',
        'seq',
        'turn',
        'epoch',
        'type',
        'payload',
      });
      id4(value['session_id']);
      integer(1, 2147483647)(value['seq']);
      final type = text(1, 32)(value['type']);
      final epoch = integer(0, 2147483647)(value['epoch']);
      if (type == 'ready') {
        require(value['turn'] == null && epoch == 0);
      } else {
        id4(value['turn']);
        require(epoch != 0);
      }
      final payload = asObject(value['payload']);
      switch (type) {
        case 'ready' || 'listening' || 'interrupt' || 'job_draft_ready':
          fields(payload, {});
        case 'played' || 'answer':
          fields(payload, {'track_sid'});
          text(1, 128)(payload['track_sid']);
        case 'timing':
          fields(payload, {'kind', 'ms'});
          oneOf(['first_audio', 'local_mute'])(payload['kind']);
          integer(0, 60000)(payload['ms']);
        case 'transcript':
          fields(payload, {'text'});
          text(1, 2048)(payload['text']);
        case 'end':
          fields(payload, {'reason'});
          oneOf(['complete', 'interrupted', 'denied', 'error'])(
            payload['reason'],
          );
        case 'release_offer':
          fields(payload, {'passages', 'digest', 'provider', 'origin'});
          _release(payload);
          final passages = payload['passages'];
          require(passages is List && passages.length == 2);
          for (final passage in passages! as List) {
            require(utf8.encode(text(1, 1024)(passage)).length <= 1024);
          }
        default:
          throw const FormatException('Unknown duplex frame');
      }
    default:
      throw const FormatException('Unknown duplex model');
  }
  return asObject(freeze(value));
}

void _release(Map<String, Object?> value) {
  pattern(value['digest'], RegExp(r'^[0-9a-f]{64}$'));
  oneOf(['openai', 'anthropic'])(value['provider']);
  text(1, 254)(value['origin']);
  pattern(value['origin'], RegExp(r'^https://[a-zA-Z0-9.-]+(?::[0-9]+)?$'));
}
