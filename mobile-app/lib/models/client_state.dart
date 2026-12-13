import 'client_wire.dart';

enum SessionPhase {
  unconfigured,
  connecting,
  online,
  backoff,
  credentialsRequired,
  forbidden,
  paused,
}

final class SessionState {
  const SessionState(this.phase, {this.devices, this.error});
  final SessionPhase phase;
  final DevicePresenceSnapshot? devices;
  final String? error;
  bool get online => phase == SessionPhase.online;
}

enum ChatPhase { idle, streaming, complete, interrupted, failed }

final class ChatState {
  const ChatState({
    this.phase = ChatPhase.idle,
    this.query = '',
    this.text = '',
    this.citations = const [],
    this.error,
  });
  final ChatPhase phase;
  final String query;
  final String text;
  final List<ChatCitation> citations;
  final String? error;
}

enum VoicePhase {
  idle,
  requestingPermission,
  recording,
  uploading,
  processing,
  ready,
  failed,
}

final class VoiceState {
  const VoiceState(
    this.phase, {
    this.sent = 0,
    this.total = 0,
    this.response,
    this.error,
  });
  final VoicePhase phase;
  final int sent;
  final int total;
  final VoiceNoteResponse? response;
  final String? error;
}
