import 'package:dio/dio.dart';

import '../models/client_wire.dart';
import '../models/wire_codec.dart';
import 'credentials.dart';
import 'hub_transport.dart';

class ApprovalRepository {
  const ApprovalRepository(this.transport);
  final HubTransport transport;

  Future<DecisionReceipt> decide(
    Credentials credentials,
    ApprovalDecision decision,
    CancelToken cancel,
  ) async {
    final raw = await transport.post(
      credentials,
      '/v1/approvals/${decision.approvalId}/decide',
      body: decision.toJson(),
      cancel: cancel,
    );
    final receipt = DecisionReceipt.parse(decodeObject(raw), operator: true);
    final expected = decision.decision == 'approve' ? 'approved' : 'denied';
    if (receipt.decisionId != decision.decisionId ||
        receipt.card.state != expected ||
        receipt.card.approvalId != decision.approvalId ||
        receipt.card.jobId != decision.jobId ||
        receipt.card.targetDeviceId != decision.targetDeviceId ||
        receipt.card.approverDeviceId != decision.approverDeviceId ||
        receipt.card.actionSha256 != decision.actionSha256) {
      throw const FormatException('Mismatched decision receipt');
    }
    return receipt;
  }

  Future<ApprovalRequestCard> preview(
    Credentials credentials,
    String target,
  ) async {
    final result = await transport.post(
      credentials,
      '/v1/dev/approvals/preview',
      body: {'target_device_id': target},
    );
    return WireModel.decode('ApprovalRequestCard', result)
        as ApprovalRequestCard;
  }
}
