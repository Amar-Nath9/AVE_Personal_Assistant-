import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'ui/approval_card.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:uuid/uuid.dart';

import 'data/approval_repository.dart';
import 'data/chat_repository.dart';
import 'data/credentials.dart';
import 'data/pairing_repository.dart';
import 'data/duplex_repository.dart';
import 'data/hub_transport.dart';
import 'data/voice_repository.dart';
import 'features/approval_controller.dart';
import 'features/chat_controller.dart';
import 'features/duplex_controller.dart';
import 'dart:async';
import 'features/session_controller.dart';
import 'features/voice_controller.dart';
import 'models/client_state.dart';
import 'ui/chat_screen.dart';
import 'ui/connection_screen.dart';

final clockProvider = Provider<Clock>((_) => DateTime.now);
final nonceProvider = Provider<NonceSource>((_) => const Uuid().v4);
final credentialsProvider = Provider<SecureCredentials>(
  (_) => const PairedCredentials(
    PlatformCredentials(
      FlutterSecureStorage(
        aOptions: AndroidOptions(encryptedSharedPreferences: true),
      ),
    ),
  ),
);
final transportProvider = Provider<HubTransport>(
  (ref) =>
      PrivateHubTransport(ref.watch(clockProvider), ref.watch(nonceProvider)),
);
final sessionProvider = ChangeNotifierProvider<SessionController>(
  (ref) => SessionController(
    ref.watch(credentialsProvider),
    ChatRepository(
      ref.watch(transportProvider),
      ref.watch(clockProvider),
      ref.watch(nonceProvider),
    ),
  ),
);
final chatProvider = ChangeNotifierProvider<ChatController>(
  (ref) => ChatController(ref.read(sessionProvider), ref.watch(nonceProvider)),
);
final approvalProvider = ChangeNotifierProvider<ApprovalController>(
  (ref) => ApprovalController(
    ref.read(sessionProvider),
    ApprovalRepository(ref.watch(transportProvider)),
    ref.watch(nonceProvider),
  ),
);
final voiceProvider = ChangeNotifierProvider<VoiceController>(
  (ref) => VoiceController(
    ref.read(sessionProvider),
    VoiceRepository(ref.watch(transportProvider), DeviceVoiceMedia()),
    ref.watch(nonceProvider),
  ),
);

final duplexProvider = ChangeNotifierProvider<DuplexController>((ref) {
  final notes = ref.read(voiceProvider);
  final transport = PrivateHubTransport(
    ref.watch(clockProvider),
    ref.watch(nonceProvider),
  );
  final repo = DuplexRepository(transport, ref.watch(nonceProvider));
  return DuplexController(ref.read(sessionProvider), repo, () async {
    await notes.cancel();
    return notes.repository.media.permission();
  });
});

class AveApp extends ConsumerStatefulWidget {
  const AveApp({super.key});

  @override
  ConsumerState<AveApp> createState() => _AveAppState();
}

class _AveAppState extends ConsumerState<AveApp> with WidgetsBindingObserver {
  bool configure = false;
  final navigator = GlobalKey<NavigatorState>();

  Future<void> _notificationReview() async {
    String? approval;
    try {
      approval = await const PairingRepository().openApproval();
    } on MissingPluginException {
      return;
    }
    final page = navigator.currentContext;
    if (!mounted || approval == null || page == null || !page.mounted) return;
    final controller = ref.read(approvalProvider);
    await showDialog<void>(
      context: page,
      builder: (dialog) => AlertDialog(
        title: const Text('Review approval'),
        content: ListenableBuilder(
          listenable: controller,
          builder: (_, _) {
            for (final card in controller.cards) {
              if (card.approvalId == approval &&
                  card.state == 'pending' &&
                  controller.remaining(card) > Duration.zero &&
                  controller.session.state.online) {
                return ApprovalCard(card: card, controller: controller);
              }
            }
            return const Text(
              'Waiting for the Hub. The request may have expired.',
            );
          },
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(dialog),
            child: const Text('Close'),
          ),
        ],
      ),
    );
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    PairingRepository.channel.setMethodCallHandler((call) async {
      if (!mounted) return;
      if (call.method == 'networkChanged') {
        ref.read(sessionProvider).networkChanged();
      }
      if (call.method == 'approvalOpened') unawaited(_notificationReview());
    });
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) {
        ref.read(sessionProvider).reconnect();
        unawaited(_notificationReview());
      }
    });
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    final session = ref.read(sessionProvider);
    if (state == AppLifecycleState.resumed) {
      session.resume();
    } else if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.hidden ||
        state == AppLifecycleState.detached) {
      unawaited(ref.read(duplexProvider).stop());
      session.pause();
    }
  }

  @override
  void dispose() {
    PairingRepository.channel.setMethodCallHandler(null);
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final session = ref.watch(sessionProvider);
    final chat = ref.watch(chatProvider);
    final voice = ref.watch(voiceProvider);
    final approvals = ref.watch(approvalProvider);
    final duplex = ref.watch(duplexProvider);
    final phase = session.state.phase;
    final needsCredentials =
        phase == SessionPhase.unconfigured ||
        phase == SessionPhase.credentialsRequired ||
        phase == SessionPhase.forbidden;
    return MaterialApp(
      navigatorKey: navigator,
      title: 'AVE',
      theme: ThemeData(
        colorScheme: ColorScheme.fromSeed(seedColor: const Color(0xff005f56)),
        useMaterial3: true,
      ),
      darkTheme: ThemeData(
        colorScheme: ColorScheme.fromSeed(
          seedColor: const Color(0xff69d6b9),
          brightness: Brightness.dark,
        ),
        useMaterial3: true,
      ),
      home: configure || needsCredentials
          ? ConnectionScreen(
              session: session,
              reason: phase == SessionPhase.credentialsRequired
                  ? 'Your device token has expired.'
                  : phase == SessionPhase.forbidden
                  ? 'This device no longer has access.'
                  : null,
              onSaved: () => setState(() => configure = false),
              onCancel: needsCredentials
                  ? null
                  : () => setState(() => configure = false),
            )
          : ChatScreen(
              session: session,
              chat: chat,
              voice: voice,
              approvals: approvals,
              duplex: duplex,
              settings: () {
                unawaited(duplex.stop());
                setState(() => configure = true);
              },
            ),
    );
  }
}
