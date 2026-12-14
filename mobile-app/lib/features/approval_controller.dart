import 'dart:async';
import 'dart:math';

import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';

import '../data/approval_repository.dart';
import '../data/hub_transport.dart';
import '../models/client_state.dart';
import '../models/client_wire.dart';
import 'session_controller.dart';

class ApprovalController extends ChangeNotifier {
  ApprovalController(
    this.session,
    this.repository,
    this.nonce, {
    Duration Function()? elapsed,
  }) : _epoch = session.credentialEpoch {
    final watch = Stopwatch()..start();
    _elapsed = elapsed ?? (() => watch.elapsed);
    _subscription = session.frames.listen(_frame);
    session.addListener(_connection);
  }

  final SessionController session;
  final ApprovalRepository repository;
  final NonceSource nonce;
  late final StreamSubscription<WireModel> _subscription;
  final _cards = <String, ApprovalRequestCard>{};
  final _attempts = <String, ApprovalDecision>{};
  final _sending = <String, CancelToken>{};
  final _errors = <String, String>{};
  List<ApprovalRequestCard> get cards => List.unmodifiable(_cards.values);
  String? errorFor(String id) => _errors[id];
  bool sending(String id) => _sending.containsKey(id);
  ApprovalDecision? attemptFor(String id) => _attempts[id];
  Timer? _timer;
  late final Duration Function() _elapsed;
  Duration _readyAt = Duration.zero;
  DateTime? _serverTime;
  int _epoch;
  bool _disposed = false;

  Duration remaining(ApprovalRequestCard card) {
    final serverTime = _serverTime;
    if (serverTime == null) return Duration.zero;
    return Duration(
      milliseconds: max(
        0,
        card.expiresAt.difference(serverTime).inMilliseconds -
            (_elapsed() - _readyAt).inMilliseconds,
      ),
    );
  }

  void _frame(WireModel value) {
    if (value is Ready) {
      _serverTime = value.serverTime;
      _readyAt = _elapsed();
      _cards.removeWhere((_, card) => card.state == 'pending');
      _timer?.cancel();
      _timer = Timer.periodic(
        const Duration(milliseconds: 200),
        (_) => notifyListeners(),
      );
    } else if (value is ApprovalRequestCard) {
      _cards[value.approvalId] = value;
      if (value.state != 'pending') {
        _errors.remove(value.approvalId);
        _attempts.remove(value.approvalId);
      }
    } else {
      return;
    }
    notifyListeners();
  }

  Future<void> decide(ApprovalRequestCard card, String choice) async {
    final id = card.approvalId;
    final pending = _attempts[id];
    if (_sending.containsKey(id) ||
        _cards[id]?.state != 'pending' ||
        (pending != null && pending.decision != choice) ||
        (pending == null && remaining(card) == Duration.zero)) {
      return;
    }
    final decision =
        pending ??
        ApprovalDecision.fromJson({
          for (final key in [
            'approval_id',
            'job_id',
            'target_device_id',
            'approver_device_id',
            'action_sha256',
          ])
            key: card.toJson()[key],
          'decision_id': nonce(),
          'decision': choice,
        });
    _attempts[id] = decision;
    _errors.remove(id);
    final cancel = _sending[id] = CancelToken();
    final epoch = _epoch;
    notifyListeners();
    try {
      final credentials = await session.auth();
      DecisionReceipt receipt;
      try {
        receipt = await repository.decide(credentials, decision, cancel);
      } on HubFailure catch (error) {
        if (error.status != 401 || cancel.isCancelled) rethrow;
        final renewed = await session.refreshRejected(credentials);
        if (renewed == null || cancel.isCancelled) rethrow;
        receipt = await repository.decide(renewed, decision, cancel);
      }
      if (!_disposed && epoch == _epoch) _frame(receipt.card);
    } on HubFailure catch (error) {
      if (!_disposed && epoch == _epoch && _cards[id]?.state != 'pending') {
        return;
      }
      if (!_disposed && epoch == _epoch) {
        _errors[id] = error.code;
        if ([403, 404, 409, 410].contains(error.status)) _attempts.remove(id);
      }
    } on Object {
      if (!_disposed && epoch == _epoch && _cards[id]?.state == 'pending') {
        _errors[id] = 'Decision unconfirmed';
      }
    } finally {
      if (!_disposed && epoch == _epoch && identical(_sending[id], cancel)) {
        _sending.remove(id);
        notifyListeners();
      }
    }
  }

  Future<void> preview(String target) async {
    final epoch = _epoch;
    final credentials = await session.auth();
    final card = await repository.preview(credentials, target);
    if (!_disposed && epoch == _epoch) _frame(card);
  }

  void _connection() {
    if (session.state.phase == SessionPhase.paused) _timer?.cancel();
    if (_epoch == session.credentialEpoch) return;
    _epoch = session.credentialEpoch;
    _cancel();
    _cards.clear();
    _attempts.clear();
    _errors.clear();
    notifyListeners();
  }

  void _cancel() {
    for (final request in _sending.values) {
      request.cancel();
    }
    _sending.clear();
    _timer?.cancel();
  }

  @override
  void dispose() {
    _disposed = true;
    _cancel();
    session.removeListener(_connection);
    unawaited(_subscription.cancel());
    super.dispose();
  }
}
