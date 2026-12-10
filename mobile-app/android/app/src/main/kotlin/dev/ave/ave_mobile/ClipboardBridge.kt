package dev.ave.ave_mobile

import android.app.Activity
import android.content.ClipData
import android.content.ClipboardManager
import android.os.Handler
import android.os.Looper
import android.util.Base64
import org.json.JSONObject
import java.nio.ByteBuffer
import java.text.Normalizer
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.UUID
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

internal class ClipboardBridge(private val activity: Activity) {
    private data class Pairing(val id: String, val src: String, val dst: String, val secret: ByteArray, val phrase: String)
    private val prefs = activity.getSharedPreferences("ave.clipboard.counters", Activity.MODE_PRIVATE)
    private var pairing: Pairing? = null
    private var incoming: JSONObject? = null

    private fun focused() = activity.hasWindowFocus() &&
        !activity.getSystemService(android.app.KeyguardManager::class.java).isDeviceLocked

    fun configure(id: String, src: String, dst: String, key: String, phrase: String) {
        require(focused() && src != dst)
        val secret = Base64.decode(key, Base64.URL_SAFE or Base64.NO_WRAP)
        require(secret.size == 32)
        val pair = Pairing(identifier(id), identifier(src), identifier(dst), secret, eligible(phrase))
        val fingerprint = java.security.MessageDigest.getInstance("SHA-256").digest(
            secret + "$src:$dst".toByteArray(Charsets.UTF_8))
        val encoded = Base64.encodeToString(fingerprint, Base64.NO_WRAP)
        val previous = prefs.getString("pair:$id", null)
        require(previous == null || previous == encoded)
        check(prefs.edit().putString("pair:$id", encoded).commit())
        pairing?.secret?.fill(0)
        incoming = null
        pairing = pair
    }

    private fun eligible(value: String): String {
        val text = Normalizer.normalize(value, Normalizer.Form.NFC)
        require(text.isNotBlank() && text.toByteArray(Charsets.UTF_8).size <= 128 &&
            text.none { it.isDigit() || it.isISOControl() } &&
            !Regex("https?[:/]|otp|password|secret|token|credential|passcode|api.?key|bearer", RegexOption.IGNORE_CASE)
                .containsMatchIn(text))
        return text
    }

    private fun time() = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.ROOT).apply {
        timeZone = TimeZone.getTimeZone("UTC"); isLenient = false
    }

    private fun codec(mode: Int, pair: Pairing, seq: Long, header: JSONObject): Cipher {
        val nonce = ByteBuffer.allocate(12).putInt(0).putLong(seq).array()
        return Cipher.getInstance("AES/GCM/NoPadding").apply {
            init(mode, SecretKeySpec(pair.secret, "AES"), GCMParameterSpec(128, nonce))
            updateAAD(canonical(header).toByteArray(Charsets.UTF_8))
        }
    }

    fun share(callback: (Boolean) -> Unit) {
        val pair = requireNotNull(pairing)
        require(focused())
        val credentials = requireNotNull(NodeCredentials.read(activity))
        require(credentials.device == pair.src)
        val counter = "sent:${pair.id}"
        val seq = Math.addExact(prefs.getLong(counter, 0), 1)
        check(prefs.edit().putLong(counter, seq).commit())
        val now = System.currentTimeMillis() / 1000 * 1000
        val parcel = JSONObject().put("v", 1L).put("id", UUID.randomUUID().toString())
            .put("key_id", pair.id).put("src", pair.src).put("dst", pair.dst).put("seq", seq)
            .put("issued_at", time().format(Date(now))).put("expires_at", time().format(Date(now + 30_000)))
        val sealed = codec(Cipher.ENCRYPT_MODE, pair, seq, parcel).doFinal(pair.phrase.toByteArray(Charsets.UTF_8))
        parcel.put("ciphertext", Base64.encodeToString(sealed, Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP))
        exchange(credentials, "/v1/operator/clipboard", parcel) { code, _ -> callback(code == 202) }
    }

    fun fetch(callback: (String?) -> Unit) {
        val pair = requireNotNull(pairing)
        require(focused())
        val credentials = requireNotNull(NodeCredentials.read(activity))
        require(credentials.device == pair.dst)
        exchange(credentials, "/v1/operator/clipboard/next", null) { code, raw ->
            val preview = runCatching {
                require(code == 200 && raw != null && pair === pairing && focused())
                val parcel = strictObject(raw)
                val text = decrypt(pair, parcel)
                incoming = parcel
                text
            }.getOrNull()
            callback(preview)
        }
    }

    private fun decrypt(pair: Pairing, parcel: JSONObject): String {
        parcel.exact("v","id","key_id","src","dst","seq","issued_at","expires_at","ciphertext")
        require(parcel.get("v") == 1L && parcel.text("key_id") == pair.id &&
            parcel.text("src") == pair.src && parcel.text("dst") == pair.dst)
        val seq = parcel.get("seq") as Long
        require(seq > prefs.getLong("received:${pair.id}", 0))
        val issued = requireNotNull(time().parse(parcel.text("issued_at"))).time
        val expires = requireNotNull(time().parse(parcel.text("expires_at"))).time
        require(expires-issued in 1..30_000 && System.currentTimeMillis() in issued until expires)
        val header = JSONObject(parcel.toString()).apply { remove("ciphertext") }
        val bytes = Base64.decode(parcel.text("ciphertext"), Base64.URL_SAFE or Base64.NO_WRAP)
        val phrase = eligible(String(codec(Cipher.DECRYPT_MODE, pair, seq, header).doFinal(bytes), Charsets.UTF_8))
        require(phrase == pair.phrase)
        return phrase
    }

    fun accept() {
        require(focused())
        val pair = requireNotNull(pairing)
        val parcel = requireNotNull(incoming)
        val phrase = decrypt(pair, parcel)
        check(prefs.edit().putLong("received:${pair.id}", parcel.get("seq") as Long).commit())
        incoming = null
        val clipboard = activity.getSystemService(ClipboardManager::class.java)
        clipboard.setPrimaryClip(ClipData.newPlainText("AVE shared phrase", phrase))
    }

    private fun exchange(credentials: NodeCredentials, path: String, parcel: JSONObject?, callback: (Int, String?) -> Unit) {
        val transport = NodeTransport(credentials)
        transport.clipboard(path, parcel) { code, body ->
            Handler(Looper.getMainLooper()).post {
                transport.close()
                callback(code, body)
            }
        }
    }

    fun close() {
        pairing?.secret?.fill(0)
        pairing = null
        incoming = null
    }
}
