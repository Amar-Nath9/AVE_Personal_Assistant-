package dev.ave.ave_mobile

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import android.util.Base64
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters
import org.bouncycastle.crypto.signers.Ed25519Signer
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.Proxy
import java.security.KeyStore
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.UUID
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

internal class PairingFailure(val status: Int) : IOException("Pairing or refresh failed")

internal class PairingBroker private constructor(private val context: Context, private val role: String) {
    private val alias = "ave.pair.v2.$role"
    private val file = AtomicFile(File(context.noBackupFilesDir, alias))
    private var current: Access? = null
    private data class Access(val origin: String, val device: String, val token: String, val expiry: Long, val keyId: String) {
        val refreshAt = expiry - 120 - SecureRandom().nextInt(31)
        fun wire() = mapOf("origin" to origin, "token" to token, "deviceId" to device, "keyId" to keyId,
            "refreshAt" to refreshAt.toString())
    }

    companion object {
        internal val client = OkHttpClient.Builder().proxy(Proxy.NO_PROXY)
            .followRedirects(false).followSslRedirects(false).callTimeout(10, TimeUnit.SECONDS)
            .pingInterval(15, TimeUnit.SECONDS).build()
        private val instances = mutableMapOf<String, PairingBroker>()

        @Synchronized fun get(context: Context, role: String): PairingBroker {
            require(role == "client" || role == "node")
            return instances.getOrPut(role) { PairingBroker(context.applicationContext, role) }
        }

        fun origin(text: String): String {
            val url = text.toHttpUrl()
            require(url.isHttps && url.host.endsWith(".ts.net") && url.port == 443 &&
                url.encodedPath == "/" && url.query == null && url.fragment == null &&
                url.username.isEmpty() && url.password.isEmpty())
            return "https://${url.host}"
        }

        fun nonceHeaders(request: Request.Builder, nonce: String = UUID.randomUUID().toString(),
                         timestamp: Long = System.currentTimeMillis() / 1000): Request.Builder =
            request.header("X-Request-Nonce", nonce).header("X-Request-Timestamp", timestamp.toString())

        private fun encoded(data: ByteArray): String =
            Base64.encodeToString(data, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)

        private fun decoded(value: String): ByteArray = Base64.decode(value, Base64.URL_SAFE).also {
            require(encoded(it) == value)
        }

        internal fun proof(path: String, origin: String, timestamp: Long, nonce: String, body: JSONObject): ByteArray {
            val canonical = body.keys().asSequence().sorted().joinToString(",", "{", "}") { name ->
                val value = body.get(name) as String
                require(value.matches(Regex("[A-Za-z0-9_-]+")))
                "\"$name\":\"$value\""
            }
            val digest = MessageDigest.getInstance("SHA-256").digest(canonical.toByteArray())
                .joinToString("") { "%02x".format(it.toInt() and 255) }
            return listOf("AVE1", "POST", path, origin, timestamp.toString(), nonce, digest)
                .joinToString("\n").toByteArray(Charsets.UTF_8)
        }
    }

    private fun store() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    private fun key(create: Boolean): SecretKey {
        (store().getKey(alias, null) as? SecretKey)?.let { return it }
        check(create)
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        }.generateKey()
    }

    private fun load(): JSONObject {
        val encrypted = file.readFully()
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(false), GCMParameterSpec(128, encrypted.copyOfRange(0, 12)))
        cipher.updateAAD(alias.toByteArray())
        val plain = cipher.doFinal(encrypted, 12, encrypted.size - 12)
        return try { strictObject(String(plain, Charsets.UTF_8)) } finally { plain.fill(0) }
    }

    private fun save(identity: JSONObject) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key(true))
        cipher.updateAAD(alias.toByteArray())
        val plain = identity.toString().toByteArray()
        val encrypted = try { cipher.iv + cipher.doFinal(plain) } finally { plain.fill(0) }
        val output = file.startWrite()
        try {
            output.write(encrypted)
            file.finishWrite(output)
        } catch (error: Exception) {
            file.failWrite(output)
            throw error
        }
    }

    fun exists(): Boolean = file.baseFile.exists()

    @Synchronized fun clear() {
        current = null
        file.delete()
        store().deleteEntry(alias)
    }

    @Synchronized fun pair(raw: String, expectedOrigin: String): Map<String, String> {
        require(raw.length <= 4096)
        val invite = strictObject(raw)
        require(invite.get("v") == 1 || invite.get("v") == 1L)
        val endpoint = origin(invite.getString("origin"))
        require(endpoint == origin(expectedOrigin) && invite.getString("role") == role)
        val device = invite.getString("device_id")
        require(UUID.fromString(device).let { it.version() == 4 && it.toString() == device })
        val identity = if (exists()) load().also {
            require(it.getString("origin") == endpoint && it.getString("device_id") == device)
        } else {
            val seed = ByteArray(32).also { SecureRandom().nextBytes(it) }
            val value = JSONObject().put("origin", endpoint).put("device_id", device).put("seed", encoded(seed))
            seed.fill(0)
            save(value)
            value
        }
        val seed = decoded(identity.getString("seed"))
        val publicKey = try { Ed25519PrivateKeyParameters(seed, 0).generatePublicKey().encoded }
                        finally { seed.fill(0) }
        val access = try {
            exchange(identity, "/v1/auth/pair", mapOf("invite_id" to invite.getString("invite_id"),
                "secret" to invite.getString("secret"), "public_key" to encoded(publicKey)))
        } catch (error: PairingFailure) {
            if (error.status != 409) throw error
            exchange(identity, "/v1/auth/refresh")
        }
        current = access
        return access.wire()
    }

    @Synchronized fun credentials(force: Boolean = false, rejected: String? = null): Map<String, String>? {
        if (!exists()) return null
        val before = current
        val now = System.currentTimeMillis() / 1000
        if (before != null && before.expiry > now &&
            ((!force && now < before.refreshAt) || (rejected != null && rejected != before.token))) return before.wire()
        return try {
            exchange(load(), "/v1/auth/refresh").also { current = it }.wire()
        } catch (error: IOException) {
            if (error is PairingFailure && error.status < 500 && error.status != 429) current = null
            else if (!force && before != null && before.expiry > now) return before.wire()
            throw error
        }
    }

    private fun exchange(identity: JSONObject, path: String, extras: Map<String, String> = emptyMap()): Access {
        val endpoint = origin(identity.getString("origin"))
        val device = identity.getString("device_id")
        val body = JSONObject().put("device_id", device).put("role", role)
        extras.forEach { (name, value) -> body.put(name, value) }
        val nonce = UUID.randomUUID().toString()
        val timestamp = System.currentTimeMillis() / 1000
        val seed = decoded(identity.getString("seed"))
        try {
            val message = proof(path, endpoint, timestamp, nonce, body)
            val signer = Ed25519Signer()
            signer.init(true, Ed25519PrivateKeyParameters(seed, 0))
            signer.update(message, 0, message.size)
            body.put("signature", encoded(signer.generateSignature()))
        } finally {
            seed.fill(0)
        }
        val request = nonceHeaders(Request.Builder().url(endpoint + path), nonce, timestamp)
            .post(body.toString().toRequestBody("application/json".toMediaType())).build()
        client.newCall(request).execute().use { response ->
            if (!response.isSuccessful) throw PairingFailure(response.code)
            val input = requireNotNull(response.body).source()
            require(!input.request(8193))
            val grant = strictObject(input.readUtf8())
            require(grant.keys().asSequence().toSet() == setOf("device_id", "key_id", "access_token", "expires_at"))
            require(grant.getString("device_id") == device)
            val token = grant.getString("access_token")
            require(token.length <= 4096 && token.matches(Regex("[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+")))
            val claims = strictObject(String(decoded(token.split('.')[1]), Charsets.UTF_8))
            val expiry = claims.getLong("exp")
            require(claims.getString("sub") == device && expiry > timestamp)
            return Access(endpoint, device, token, expiry, grant.getString("key_id"))
        }
    }
}
