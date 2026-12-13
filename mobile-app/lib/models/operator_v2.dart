import 'wire_codec.dart';

final class NodeSnapshot {
  NodeSnapshot({
    required this.seq,
    required this.state,
    required this.overlay,
    required Map<String, bool> grants,
    required this.error,
  }) : grants = Map.unmodifiable(grants);

  factory NodeSnapshot.parse(Object? raw) {
    if (raw is! Map) throw const FormatException('Invalid node snapshot');
    final json = Map<String, Object?>.from(raw);
    fields(json, const {'seq', 'state', 'overlay', 'grants', 'error'});
    final state = json['state'];
    final overlay = json['overlay'];
    final grants = json['grants'];
    final error = json['error'];
    if (state is! String ||
        !const {
          'stopped',
          'starting',
          'running',
          'paused',
          'error',
        }.contains(state) ||
        overlay is! String ||
        !const {'off', 'needs_grant', 'visible'}.contains(overlay) ||
        grants is! Map ||
        (error != null && error is! String)) {
      throw const FormatException('Invalid node snapshot');
    }
    return NodeSnapshot(
      seq: integer(0, 0x7fffffff)(json['seq']),
      state: state,
      overlay: overlay,
      grants: Map<String, bool>.from(grants),
      error: error as String?,
    );
  }

  final int seq;
  final String state;
  final String overlay;
  final Map<String, bool> grants;
  final String? error;
}
