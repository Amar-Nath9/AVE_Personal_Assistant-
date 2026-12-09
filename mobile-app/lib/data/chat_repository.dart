import 'dart:convert';

import '../models/client_wire.dart';
import '../models/wire_codec.dart';
import 'credentials.dart';
import 'hub_transport.dart';

class ChatRepository {
  const ChatRepository(this.transport, this.clock, this.nonce);

  final HubTransport transport;
  final Clock clock;
  final NonceSource nonce;

  Future<HubSocket> connect(Credentials credentials) =>
      transport.connect(credentials);

  ClientWsFrame decodeFrame(Object? event) {
    if (event is! String || utf8.encode(event).length > 524288) {
      throw const FormatException('Invalid hub frame');
    }
    final frame = ClientWsFrame.fromJson(decodeObject(event));
    if (frame.type == 'chat.request') {
      throw const FormatException('Wrong frame direction');
    }
    return frame;
  }

  void send(HubSocket socket, ChatRequest request) {
    socket.send(
      jsonEncode({
        'v': 1,
        'type': 'chat.request',
        'payload': {
          'nonce': nonce(),
          'timestamp': clock().millisecondsSinceEpoch ~/ 1000,
          'request': request.toJson(),
        },
      }),
    );
  }
}
