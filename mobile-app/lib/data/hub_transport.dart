import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:dio/dio.dart';
import 'package:web_socket_channel/io.dart';

import '../models/wire_codec.dart';
import 'credentials.dart';

typedef Clock = DateTime Function();
typedef NonceSource = String Function();

final class HubFailure implements Exception {
  const HubFailure(this.status, this.code);
  final int status;
  final String code;
}

abstract interface class HubSocket {
  Stream<Object?> get events;
  int? get closeCode;
  void send(String frame);
  Future<void> close();
}

abstract interface class HubTransport {
  Future<HubSocket> connect(Credentials credentials);
  Future<String> post(
    Credentials credentials,
    String path, {
    required Object body,
    String contentType = 'application/json',
    String? requestId,
    ProgressCallback? progress,
    CancelToken? cancel,
    int limit = 524288,
  });
}

final class PrivateHubTransport implements HubTransport {
  PrivateHubTransport(this.clock, this.nonce)
    : _http = Dio(
        BaseOptions(
          followRedirects: false,
          connectTimeout: const Duration(seconds: 10),
          receiveTimeout: const Duration(seconds: 130),
          sendTimeout: const Duration(seconds: 60),
        ),
      );

  final Clock clock;
  final NonceSource nonce;
  final Dio _http;
  Credentials? _v2Credentials;

  int get timestamp => clock().millisecondsSinceEpoch ~/ 1000;

  Map<String, String> headers(Credentials value) => {
    'Authorization': 'Bearer ${value.token}',
    'X-Request-Nonce': nonce(),
    'X-Request-Timestamp': '$timestamp',
  };

  Future<void> closeDuplex(Credentials credentials, String path) async {
    if (!RegExp(r'^/v1/client/duplex/sessions/[0-9a-f-]{36}$').hasMatch(path)) {
      throw const FormatException('Invalid duplex route');
    }
    final uri = credentials.origin.replace(path: path);
    try {
      final response = await _http.deleteUri<void>(
        uri,
        options: Options(
          headers: headers(credentials),
          receiveTimeout: const Duration(seconds: 3),
        ),
      );
      if (response.statusCode != 204) throw const HubFailure(0, 'close_failed');
    } on DioException {
      throw const HubFailure(0, 'connection_failed');
    }
  }

  @override
  Future<HubSocket> connect(Credentials credentials) async {
    final uri = credentials.origin.replace(
      scheme: 'wss',
      path: '/v1/client/ws',
    );
    final client = _NoRedirectClient();
    try {
      final socket = await WebSocket.connect(
        uri.toString(),
        headers: headers(credentials),
        customClient: client,
        protocols: const ['ave.operator.v2', 'ave.operator.v1'],
      ).timeout(const Duration(seconds: 10));
      _v2Credentials = socket.protocol == 'ave.operator.v2'
          ? credentials
          : null;
      return _ChannelSocket(
        IOWebSocketChannel(socket),
        client,
        socket.protocol,
      );
    } on WebSocketException catch (error) {
      client.close(force: true);
      final status = int.tryParse(
        RegExp(
              r'HTTP status code: (\d+)',
            ).firstMatch(error.message)?.group(1) ??
            '',
      );
      throw HubFailure(status ?? 0, 'connection_failed');
    } catch (_) {
      client.close(force: true);
      rethrow;
    }
  }

  static bool operatorSocket(HubSocket? socket) =>
      socket is _ChannelSocket &&
      const {'ave.operator.v1', 'ave.operator.v2'}.contains(socket.protocol);

  Future<String> submitOperatorJob(
    Credentials credentials,
    Map<String, Object?> payload,
  ) async {
    final raw = await post(credentials, '/v1/jobs', body: payload, limit: 8192);
    return id(decodeObject(raw)['job_id']);
  }

  Future<Map<String, Object?>> operatorGet(
    Credentials credentials,
    String path,
  ) async {
    try {
      final response = await _http.getUri<ResponseBody>(
        credentials.origin.replace(path: path),
        options: Options(
          headers: headers(credentials),
          responseType: ResponseType.stream,
        ),
      );
      final bytes = <int>[];
      await for (final chunk in response.data!.stream) {
        if (bytes.length + chunk.length > 65536) {
          throw const HubFailure(413, 'too_large');
        }
        bytes.addAll(chunk);
      }
      return decodeObject(utf8.decode(bytes));
    } on DioException catch (error) {
      throw HubFailure(error.response?.statusCode ?? 0, 'request_failed');
    }
  }

  Future<Map<String, Object?>> cloudProvider(Credentials credentials) async {
    try {
      final response = await _http.getUri<String>(
        credentials.origin.replace(path: '/v1/router/provider'),
        options: Options(
          headers: headers(credentials),
          responseType: ResponseType.plain,
        ),
      );
      final raw = response.data;
      if (raw == null || raw.length > 4096) {
        throw const FormatException('Invalid cloud provider response');
      }
      return decodeObject(raw);
    } on DioException {
      throw const HubFailure(0, 'connection_failed');
    }
  }

  @override
  Future<String> post(
    Credentials credentials,
    String path, {
    required Object body,
    String contentType = 'application/json',
    String? requestId,
    ProgressCallback? progress,
    CancelToken? cancel,
    int limit = 524288,
  }) async {
    final route = Uri.parse(path);
    if (!path.startsWith('/') ||
        route.hasAuthority ||
        route.hasScheme ||
        route.hasFragment) {
      throw const FormatException('Invalid hub route');
    }
    final uri = credentials.origin.replace(
      path: route.path,
      query: route.hasQuery ? route.query : null,
    );
    try {
      final response = await _http.postUri<ResponseBody>(
        uri,
        data: body,
        options: Options(
          contentType: contentType,
          responseType: ResponseType.stream,
          validateStatus: (_) => true,
          headers: {
            ...headers(credentials),
            'X-Request-ID': ?requestId,
            if (route.path == '/v1/jobs') 'X-AVE-Contract': 'operator_v2',
            if (route.path.startsWith('/v1/approvals/'))
              'X-AVE-Contract': _v2Credentials?.sameDevice(credentials) == true
                  ? 'operator_v2'
                  : 'operator_v1',
          },
        ),
        onSendProgress: progress,
        cancelToken: cancel,
      );
      final bytes = <int>[];
      await for (final chunk in response.data!.stream) {
        if (bytes.length + chunk.length > limit) {
          throw const HubFailure(413, 'too_large');
        }
        bytes.addAll(chunk);
      }
      final raw = utf8.decode(bytes);
      final status = response.statusCode ?? 0;
      if (status < 200 || status >= 300) {
        String code = 'request_failed';
        try {
          final error = decodeObject(raw)['error'];
          if (errorCodes.contains(error)) code = error! as String;
        } on FormatException {
          // A proxy may return an HTML denial.
        }
        throw HubFailure(status, code);
      }
      return raw;
    } on DioException {
      throw const HubFailure(0, 'connection_failed');
    }
  }
}

final class _NoRedirectClient implements HttpClient {
  final HttpClient delegate = HttpClient()
    ..connectionTimeout = const Duration(seconds: 10);

  @override
  Future<HttpClientRequest> openUrl(String method, Uri url) async =>
      (await delegate.openUrl(method, url))..followRedirects = false;

  @override
  void close({bool force = false}) => delegate.close(force: force);

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

final class _ChannelSocket implements HubSocket {
  _ChannelSocket(this.channel, this.client, this.protocol);
  final String? protocol;
  final IOWebSocketChannel channel;
  final _NoRedirectClient client;
  @override
  Stream<Object?> get events => channel.stream;
  @override
  int? get closeCode => channel.closeCode;
  @override
  void send(String frame) => channel.sink.add(frame);
  @override
  Future<void> close() async {
    try {
      await channel.sink.close().timeout(const Duration(seconds: 2));
    } on TimeoutException {
      return;
    } finally {
      client.close(force: true);
    }
  }
}
