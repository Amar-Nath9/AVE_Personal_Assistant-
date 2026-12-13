import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';

import '../data/hub_transport.dart';
import '../models/client_state.dart';
import '../models/client_wire.dart';
import 'session_controller.dart';

class ChatController extends ChangeNotifier {
  ChatController(this.session, this.nonce) : _epoch = session.credentialEpoch {
    _subscription = session.frames.listen(_frame);
    session.addListener(_connection);
  }

  final SessionController session;
  final NonceSource nonce;
  late final StreamSubscription<WireModel> _subscription;
  ChatState _state = const ChatState();
  ChatState get state => _state;
  String? _request;
  final _received = <String>[];
  int _epoch;

  void _set(ChatState next) {
    _state = next;
    notifyListeners();
  }

  void ask(String query, {Map<String, Object?>? release}) {
    if (state.phase == ChatPhase.streaming || !session.state.online) return;
    try {
      final request = ChatRequest.fromJson({
        'request_id': nonce(),
        'query': query,
      });
      _request = request.requestId;
      _received.clear();
      _set(ChatState(phase: ChatPhase.streaming, query: query));
      session.send(request, release: release);
    } on Object {
      _fail('Could not send the question');
    }
  }

  void retry() => ask(state.query);

  void _frame(WireModel frame) {
    if (state.phase != ChatPhase.streaming) return;
    if (frame is ClientError && frame.requestId == _request) {
      _fail(
        frame.code == 'interrupted'
            ? 'Source access changed. Retry the question.'
            : frame.code,
      );
    }
    if (frame is! ChatStreamChunk || frame.requestId != _request) return;
    final raw = jsonEncode(frame.toJson());
    if (frame.index < _received.length && _received[frame.index] == raw) return;
    if (frame.index != _received.length ||
        (state.text + frame.text).runes.length > 4096) {
      _fail('The answer stream was incomplete');
      return;
    }
    _received.add(raw);
    if (frame.kind == 'token') {
      _set(
        ChatState(
          phase: ChatPhase.streaming,
          query: state.query,
          text: state.text + frame.text,
        ),
      );
    } else {
      _set(
        ChatState(
          phase: ChatPhase.complete,
          query: state.query,
          text: state.text,
          citations: frame.citations,
        ),
      );
    }
  }

  void _fail(String message) => _set(
    ChatState(phase: ChatPhase.failed, query: state.query, error: message),
  );

  void _connection() {
    if (_epoch != session.credentialEpoch) {
      _epoch = session.credentialEpoch;
      _set(const ChatState());
    } else if (state.phase == ChatPhase.streaming && !session.state.online) {
      _set(
        ChatState(
          phase: ChatPhase.interrupted,
          query: state.query,
          text: state.text,
          error: 'Connection lost. Retry to start a new answer.',
        ),
      );
    }
  }

  @override
  void dispose() {
    session.removeListener(_connection);
    unawaited(_subscription.cancel());
    super.dispose();
  }
}
