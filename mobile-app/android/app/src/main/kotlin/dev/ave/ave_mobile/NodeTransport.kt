package dev.ave.ave_mobile

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.security.KeyStore
import java.util.UUID
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

internal data class NodeCredentials(val origin: HttpUrl, val token: String, val device: String, val expiry: Long) {
    companion object {
        private const val ALIAS = "ave.executor.credentials.v1"
        private const val PREF = "executor_credentials"
        private val REQUIRED = setOf("node:heartbeat", "node:connect", "node:execute")

        internal fun parse(origin: String, token: String): NodeCredentials {
            val url = origin.toHttpUrl()
            require(url.isHttps && url.host.endsWith(".ts.net") && url.encodedPath == "/" &&
                url.query == null && url.fragment == null && url.username.isEmpty() && url.password.isEmpty())
            require(token.length <= 4096 && token.matches(Regex("[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+")))
            val data = JSONObject(String(Base64.decode(token.split('.')[1], Base64.URL_SAFE or Base64.NO_WRAP), Charsets.UTF_8))
            val scopes = data.getJSONArray("scopes")
            require((0 until scopes.length()).map(scopes::getString).toSet().let { it.containsAll(REQUIRED) && it.all { scope -> scope in REQUIRED || scope.startsWith("clipboard:") } })
            val device = data.getString("sub")
            require(UUID.fromString(device).toString() == device)
            return NodeCredentials(url, token, device, data.getLong("exp"))
        }

        private fun key(create: Boolean): SecretKey {
            val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
            check(create)
            return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
                init(KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
            }.generateKey()
        }

        fun save(context: Context, endpoint: String, token: String) {
            val credentials = parse(endpoint, token)
            require(credentials.expiry > System.currentTimeMillis() / 1000)
            val data = JSONObject().put("origin", credentials.origin.toString()).put("token", token)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, key(true))
            val bytes = cipher.iv + cipher.doFinal(data.toString().toByteArray(Charsets.UTF_8))
            check(context.getSharedPreferences(PREF, Context.MODE_PRIVATE).edit()
                .putString("sealed", Base64.encodeToString(bytes, Base64.NO_WRAP)).commit())
        }

        fun read(context: Context): NodeCredentials? {
            val encoded = context.getSharedPreferences(PREF, Context.MODE_PRIVATE).getString("sealed", null) ?: return null
            val bytes = Base64.decode(encoded, Base64.NO_WRAP)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key(false), GCMParameterSpec(128, bytes.copyOfRange(0, 12)))
            val data = JSONObject(String(cipher.doFinal(bytes.copyOfRange(12, bytes.size)), Charsets.UTF_8))
            return parse(data.getString("origin"), data.getString("token"))
                .takeIf { it.expiry > System.currentTimeMillis() / 1000 }
        }
    }
}

internal class NodeTransport(private val credentials: NodeCredentials) {
    private val client = OkHttpClient.Builder().followRedirects(false).followSslRedirects(false)
        .pingInterval(20, TimeUnit.SECONDS).callTimeout(10, TimeUnit.SECONDS).build()
    private var socket: WebSocket? = null
    val instance = UUID.randomUUID().toString()

    private fun request(path: String): Request.Builder = Request.Builder()
        .url(requireNotNull(credentials.origin.resolve(path)))
        .header("Authorization", "Bearer ${credentials.token}")
        .header("X-Request-Timestamp", (System.currentTimeMillis() / 1000).toString())
        .header("X-Request-Nonce", UUID.randomUUID().toString())

    fun expiresSoon() = credentials.expiry - System.currentTimeMillis() / 1000 <= 120
    fun accessToken() = credentials.token

    fun heartbeat(status: (Int) -> Unit = {}) {
        val caps = JSONObject().put("cpu_cores", Runtime.getRuntime().availableProcessors())
            .put("memory_bytes", Runtime.getRuntime().maxMemory()).put("tools", JSONArray())
        val body = JSONObject().put("device_id", credentials.device).put("os", "android")
            .put("status", "online").put("capabilities", caps).toString()
        client.newCall(request("/v1/nodes/heartbeat").post(body.toRequestBody("application/json".toMediaType())).build())
            .enqueue(object : okhttp3.Callback {
                override fun onFailure(call: okhttp3.Call, e: java.io.IOException) = Unit
                override fun onResponse(call: okhttp3.Call, response: Response) {
                    val code = response.code
                    response.close()
                    status(code)
                }
            })
    }

    fun connect(tools: List<String>, status: (String) -> Unit, receive: (String) -> Unit) {
        val request = request("/v1/operator/node").header("Sec-WebSocket-Protocol", "ave.executor.v1").build()
        socket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                val hello = JSONObject().put("device_id", credentials.device)
                    .put("instance", instance).put("tools", JSONArray(tools))
                if (response.header("Sec-WebSocket-Protocol") != "ave.executor.v1") {
                    webSocket.cancel()
                    status("error")
                    return
                }
                webSocket.send(JSONObject().put("v", 1).put("type", "hello").put("payload", hello).toString())
                status("running")
            }
            override fun onMessage(webSocket: WebSocket, text: String) {
                receive(text)
            }
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(code, null)
                status("error")
            }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                val code = response?.code
                response?.close()
                status(if (code == 403) "forbidden" else if (code == 401) "unauthenticated" else "error")
            }
        })
    }

    fun send(type: String, payload: JSONObject) {
        socket?.send(JSONObject().put("v", 1).put("type", type).put("payload", payload).toString())
    }

    fun authorize(draft: ReviewedDraft, callback: (Boolean) -> Unit) =
        authorize(draft.job, draft.effect, draft.lease, draft.digest, callback)

    fun authorize(job: String, effect: String, lease: String, digest: String, callback: (Boolean) -> Unit) {
        val body = JSONObject().put("lease_id", lease).put("digest", digest).toString()
        val grant = request("/v1/jobs/${job}/effects/${effect}/authorize")
            .header("X-AVE-Instance", instance)
            .post(body.toRequestBody("application/json".toMediaType())).build()
        client.newCall(grant).enqueue(object : okhttp3.Callback {
            override fun onFailure(call: okhttp3.Call, e: java.io.IOException) = callback(false)
            override fun onResponse(call: okhttp3.Call, response: Response) {
                response.use { callback(it.code == 204) }
            }
        })
    }

    fun clipboard(path: String, parcel: JSONObject?, callback: (Int, String?) -> Unit) {
        val query = request(path)
        if (parcel != null) query.post(parcel.toString().toRequestBody("application/json".toMediaType()))
        client.newCall(query.build()).enqueue(object : okhttp3.Callback {
            override fun onFailure(call: okhttp3.Call, e: java.io.IOException) = callback(0, null)
            override fun onResponse(call: okhttp3.Call, response: Response) {
                response.use {
                    val result = runCatching {
                        val source = it.body?.source()
                        if (source != null && source.request(2049)) null else source?.readUtf8()
                    }.getOrNull()
                    callback(it.code, result)
                }
            }
        })
    }

    fun close() {
        socket?.cancel()
        client.dispatcher.cancelAll()
        client.connectionPool.evictAll()
        client.dispatcher.executorService.shutdown()
    }
}
