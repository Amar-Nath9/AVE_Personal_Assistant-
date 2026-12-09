// Immutable wire objects. Factories validate each field before storing it.
import 'wire_codec.dart';
import 'wire_codec.dart' as codec show text, status;

abstract class WireModel {
  WireModel._(Map<String, Object?> json)
    : _json = freeze(json) as Map<String, Object?>;
  final Map<String, Object?> _json;
  Map<String, Object?> toJson() => _json;

  static WireModel decode(String model, String raw) {
    final map = decodeObject(raw);
    return switch (model) {
      'ChatRequest' => ChatRequest.fromJson(map),
      'ChatCitation' => ChatCitation.fromJson(map),
      'ChatStreamChunk' => ChatStreamChunk.fromJson(map),
      'DeviceSummary' => DeviceSummary.fromJson(map),
      'DevicePresenceSnapshot' => DevicePresenceSnapshot.fromJson(map),
      'VoiceNoteResponse' => VoiceNoteResponse.fromJson(map),
      'ApprovalRequestCard' => ApprovalRequestCard.fromJson(map),
      'ApprovalDecision' => ApprovalDecision.fromJson(map),
      'DecisionReceipt' => DecisionReceipt.fromJson(map),
      'ChatAdmission' => ChatAdmission.fromJson(map),
      'Ready' => Ready.fromJson(map),
      'ClientError' => ClientError.fromJson(map),
      'ClientWsFrame' => ClientWsFrame.fromJson(map),
      _ => throw const FormatException('Unknown contract'),
    };
  }
}

final class ChatRequest extends WireModel {
  ChatRequest._(super.json) : super._();

  factory ChatRequest.fromJson(Map<String, Object?> json) {
    fields(json, const {'request_id', 'query'});
    (id4)(json['request_id']);
    (codec.text(1, 512))(json['query']);
    final value = ChatRequest._(json);
    require(value.query.trim().isNotEmpty);
    return value;
  }

  String get requestId => (id4)(_json['request_id']);
  String get query => (codec.text(1, 512))(_json['query']);
}

final class ChatCitation extends WireModel {
  ChatCitation._(super.json) : super._();

  factory ChatCitation.fromJson(Map<String, Object?> json) {
    fields(json, const {
      'point_id',
      'device_id',
      'path',
      'revision',
      'file_sha256',
      'chunk_sha256',
      'chunk_index',
      'excerpt',
      'file_mtime',
      'hub_published_at',
      'source_status',
      'profile',
    });
    (id)(json['point_id']);
    (id)(json['device_id']);
    (filePath)(json['path']);
    (integer(1, 0x7fffffffffffffff))(json['revision']);
    (hash)(json['file_sha256']);
    (hash)(json['chunk_sha256']);
    (integer(0, 511))(json['chunk_index']);
    (codec.text(1, 512))(json['excerpt']);
    (time)(json['file_mtime']);
    (time)(json['hub_published_at']);
    (codec.status)(json['source_status']);
    (oneOf(['bge384-bm25-en-v1']))(json['profile']);
    return ChatCitation._(json);
  }

  String get pointId => (id)(_json['point_id']);
  String get deviceId => (id)(_json['device_id']);
  String get path => (filePath)(_json['path']);
  int get revision => (integer(1, 0x7fffffffffffffff))(_json['revision']);
  String get fileSha256 => (hash)(_json['file_sha256']);
  String get chunkSha256 => (hash)(_json['chunk_sha256']);
  int get chunkIndex => (integer(0, 511))(_json['chunk_index']);
  String get excerpt => (codec.text(1, 512))(_json['excerpt']);
  DateTime get fileMtime => (time)(_json['file_mtime']);
  DateTime get hubPublishedAt => (time)(_json['hub_published_at']);
  String get sourceStatus => (codec.status)(_json['source_status']);
  String get profile => (oneOf(['bge384-bm25-en-v1']))(_json['profile']);
}

final class ChatStreamChunk extends WireModel {
  ChatStreamChunk._(super.json) : super._();

  factory ChatStreamChunk.fromJson(Map<String, Object?> json) {
    fields(json, const {'request_id', 'index', 'kind', 'text', 'citations'});
    (id4)(json['request_id']);
    (integer(0, 2147483647))(json['index']);
    (oneOf(['token', 'done']))(json['kind']);
    (codec.text(0, 4096))(json['text']);
    (objects(5, ChatCitation.fromJson))(json['citations']);
    final value = ChatStreamChunk._(json);
    require(
      value.kind == 'token'
          ? value.text.isNotEmpty && value.citations.isEmpty
          : value.text.isEmpty,
    );
    return value;
  }

  String get requestId => (id4)(_json['request_id']);
  int get index => (integer(0, 2147483647))(_json['index']);
  String get kind => (oneOf(['token', 'done']))(_json['kind']);
  String get text => (codec.text(0, 4096))(_json['text']);
  List<ChatCitation> get citations =>
      (objects(5, ChatCitation.fromJson))(_json['citations']);
}

final class DeviceSummary extends WireModel {
  DeviceSummary._(super.json) : super._();

  factory DeviceSummary.fromJson(Map<String, Object?> json) {
    fields(json, const {'device_id', 'name', 'os', 'status', 'last_seen_at'});
    (id)(json['device_id']);
    (codec.text(1, 80))(json['name']);
    (oneOf(['windows', 'linux', 'macos', 'android', 'ios']))(json['os']);
    (codec.status)(json['status']);
    (nullable(time))(json['last_seen_at']);
    return DeviceSummary._(json);
  }

  String get deviceId => (id)(_json['device_id']);
  String get name => (codec.text(1, 80))(_json['name']);
  String get os =>
      (oneOf(['windows', 'linux', 'macos', 'android', 'ios']))(_json['os']);
  String get status => (codec.status)(_json['status']);
  DateTime? get lastSeenAt => (nullable(time))(_json['last_seen_at']);
}

final class DevicePresenceSnapshot extends WireModel {
  DevicePresenceSnapshot._(super.json) : super._();

  factory DevicePresenceSnapshot.fromJson(Map<String, Object?> json) {
    fields(json, const {'observed_at', 'devices'});
    (time)(json['observed_at']);
    (objects(1024, DeviceSummary.fromJson))(json['devices']);
    final value = DevicePresenceSnapshot._(json);
    final devices = value.devices;
    require(
      devices.map((device) => device.deviceId).toSet().length == devices.length,
    );
    for (var i = 1; i < devices.length; i++) {
      final left = devices[i - 1];
      final right = devices[i];
      final order = utf8Order(left.name, right.name);
      require(
        order < 0 ||
            (order == 0 && left.deviceId.compareTo(right.deviceId) < 0),
      );
    }
    return value;
  }

  DateTime get observedAt => (time)(_json['observed_at']);
  List<DeviceSummary> get devices =>
      (objects(1024, DeviceSummary.fromJson))(_json['devices']);
}

final class VoiceNoteResponse extends WireModel {
  VoiceNoteResponse._(super.json) : super._();

  factory VoiceNoteResponse.fromJson(Map<String, Object?> json) {
    fields(json, const {
      'request_id',
      'transcript',
      'answer',
      'citations',
      'tts_status',
      'audio_wav_b64',
    });
    (id4)(json['request_id']);
    (codec.text(1, 512))(json['transcript']);
    (codec.text(1, 4096))(json['answer']);
    (objects(5, ChatCitation.fromJson))(json['citations']);
    (oneOf(['omitted', 'ready', 'unavailable']))(json['tts_status']);
    (nullable(codec.text(1, 1920060)))(json['audio_wav_b64']);
    final value = VoiceNoteResponse._(json);
    require((value.ttsStatus == 'ready') == (value.audioWavB64 != null));
    if (value.audioWavB64 case final audio?) validateReplyWav(audio);
    return value;
  }

  String get requestId => (id4)(_json['request_id']);
  String get transcript => (codec.text(1, 512))(_json['transcript']);
  String get answer => (codec.text(1, 4096))(_json['answer']);
  List<ChatCitation> get citations =>
      (objects(5, ChatCitation.fromJson))(_json['citations']);
  String get ttsStatus =>
      (oneOf(['omitted', 'ready', 'unavailable']))(_json['tts_status']);
  String? get audioWavB64 =>
      (nullable(codec.text(1, 1920060)))(_json['audio_wav_b64']);
}

final class ApprovalRequestCard extends WireModel {
  ApprovalRequestCard._(super.json) : super._();

  factory ApprovalRequestCard.fromJson(Map<String, Object?> json) {
    fields(json, const {
      'approval_id',
      'job_id',
      'target_device_id',
      'approver_device_id',
      'action_sha256',
      'action',
      'action_summary',
      'risk_tier',
      'created_at',
      'expires_at',
      'state',
    });
    (id)(json['approval_id']);
    (id)(json['job_id']);
    (id)(json['target_device_id']);
    (id)(json['approver_device_id']);
    (hash)(json['action_sha256']);
    (oneOf(['preview.script']))(json['action']);
    (codec.text(1, 160))(json['action_summary']);
    (oneOf(['high']))(json['risk_tier']);
    (time)(json['created_at']);
    (time)(json['expires_at']);
    (oneOf(['pending', 'approved', 'denied', 'expired']))(json['state']);
    final value = ApprovalRequestCard._(json);
    require(
      value.expiresAt.difference(value.createdAt) ==
          const Duration(seconds: 60),
    );
    return value;
  }

  String get approvalId => (id)(_json['approval_id']);
  String get jobId => (id)(_json['job_id']);
  String get targetDeviceId => (id)(_json['target_device_id']);
  String get approverDeviceId => (id)(_json['approver_device_id']);
  String get actionSha256 => (hash)(_json['action_sha256']);
  String get action => (oneOf(['preview.script']))(_json['action']);
  String get actionSummary => (codec.text(1, 160))(_json['action_summary']);
  String get riskTier => (oneOf(['high']))(_json['risk_tier']);
  DateTime get createdAt => (time)(_json['created_at']);
  DateTime get expiresAt => (time)(_json['expires_at']);
  String get state =>
      (oneOf(['pending', 'approved', 'denied', 'expired']))(_json['state']);
}

final class ApprovalDecision extends WireModel {
  ApprovalDecision._(super.json) : super._();

  factory ApprovalDecision.fromJson(Map<String, Object?> json) {
    fields(json, const {
      'approval_id',
      'job_id',
      'target_device_id',
      'approver_device_id',
      'action_sha256',
      'decision_id',
      'decision',
    });
    (id)(json['approval_id']);
    (id)(json['job_id']);
    (id)(json['target_device_id']);
    (id)(json['approver_device_id']);
    (hash)(json['action_sha256']);
    (id4)(json['decision_id']);
    (oneOf(['approve', 'deny']))(json['decision']);
    return ApprovalDecision._(json);
  }

  String get approvalId => (id)(_json['approval_id']);
  String get jobId => (id)(_json['job_id']);
  String get targetDeviceId => (id)(_json['target_device_id']);
  String get approverDeviceId => (id)(_json['approver_device_id']);
  String get actionSha256 => (hash)(_json['action_sha256']);
  String get decisionId => (id4)(_json['decision_id']);
  String get decision => (oneOf(['approve', 'deny']))(_json['decision']);
}

final class DecisionReceipt extends WireModel {
  DecisionReceipt._(super.json) : super._();

  factory DecisionReceipt.fromJson(Map<String, Object?> json) {
    fields(json, const {'decision_id', 'card', 'decided_at'});
    (id4)(json['decision_id']);
    (object(ApprovalRequestCard.fromJson))(json['card']);
    (time)(json['decided_at']);
    return DecisionReceipt._(json);
  }

  String get decisionId => (id4)(_json['decision_id']);
  ApprovalRequestCard get card =>
      (object(ApprovalRequestCard.fromJson))(_json['card']);
  DateTime get decidedAt => (time)(_json['decided_at']);
}

final class ChatAdmission extends WireModel {
  ChatAdmission._(super.json) : super._();

  factory ChatAdmission.fromJson(Map<String, Object?> json) {
    fields(json, const {'nonce', 'timestamp', 'request'});
    (id4)(json['nonce']);
    (integer(0, 999999999999))(json['timestamp']);
    (object(ChatRequest.fromJson))(json['request']);
    return ChatAdmission._(json);
  }

  String get nonce => (id4)(_json['nonce']);
  int get timestamp => (integer(0, 999999999999))(_json['timestamp']);
  ChatRequest get request => (object(ChatRequest.fromJson))(_json['request']);
}

final class Ready extends WireModel {
  Ready._(super.json) : super._();

  factory Ready.fromJson(Map<String, Object?> json) {
    fields(json, const {'connection_id', 'server_time'});
    (id)(json['connection_id']);
    (time)(json['server_time']);
    return Ready._(json);
  }

  String get connectionId => (id)(_json['connection_id']);
  DateTime get serverTime => (time)(_json['server_time']);
}

final class ClientError extends WireModel {
  ClientError._(super.json) : super._();

  factory ClientError.fromJson(Map<String, Object?> json) {
    fields(json, const {'request_id', 'code'});
    (nullable(id4))(json['request_id']);
    (oneOf(errorCodes))(json['code']);
    return ClientError._(json);
  }

  String? get requestId => (nullable(id4))(_json['request_id']);
  String get code => (oneOf(errorCodes))(_json['code']);
}

final class ClientWsFrame extends WireModel {
  ClientWsFrame._(super.json, this.payload) : super._();

  factory ClientWsFrame.fromJson(Map<String, Object?> json) {
    fields(json, const {'v', 'type', 'payload'});
    integer(1, 1)(json['v']);
    final payload = asObject(json['payload']);
    final WireModel parsed = switch (json['type']) {
      'chat.request' => ChatAdmission.fromJson(payload),
      'ready' => Ready.fromJson(payload),
      'chat.chunk' => ChatStreamChunk.fromJson(payload),
      'devices.snapshot' => DevicePresenceSnapshot.fromJson(payload),
      'approval.card' => ApprovalRequestCard.fromJson(payload),
      'error' => ClientError.fromJson(payload),
      _ => throw const FormatException('Unknown frame'),
    };
    return ClientWsFrame._(json, parsed);
  }

  String get type => _json['type']! as String;
  final WireModel payload;
}
