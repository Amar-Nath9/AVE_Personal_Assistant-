import 'package:flutter/material.dart';

import '../models/client_wire.dart';

class CitationCard extends StatelessWidget {
  const CitationCard({
    required this.citation,
    required this.snapshot,
    required this.online,
    super.key,
  });
  final ChatCitation citation;
  final DevicePresenceSnapshot? snapshot;
  final bool online;

  @override
  Widget build(BuildContext context) {
    final status = snapshot?.devices
        .where((device) => device.deviceId == citation.deviceId)
        .firstOrNull
        ?.status;
    if (online && snapshot != null && status == null) {
      return const SizedBox.shrink();
    }
    final label = (status ?? citation.sourceStatus).toUpperCase();
    return Card(
      child: ExpansionTile(
        title: Text(citation.path),
        subtitle: Text(
          online && status != null ? label : '$label · last known',
        ),
        childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
        expandedCrossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('Device ${citation.deviceId}'),
          Text('File modified ${citation.fileMtime.toIso8601String()}'),
          Text('Published ${citation.hubPublishedAt.toIso8601String()}'),
          Text('Index profile ${citation.profile}'),
          if (!online && snapshot != null)
            Text('Observed ${snapshot!.observedAt.toIso8601String()}'),
          const SizedBox(height: 8),
          SelectableText(citation.excerpt),
        ],
      ),
    );
  }
}
