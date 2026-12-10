package dev.ave.ave_mobile

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.DocumentsContract
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction
import java.security.MessageDigest

internal object FileBridge {
    const val REQUEST = 7409
    private const val PREF = "ave.documents.scope"
    private const val KEY = "selected_text_document"

    @Suppress("DEPRECATION")
    fun select(activity: Activity) {
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
            .setType("text/plain").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION)
        activity.startActivityForResult(intent, REQUEST)
    }

    fun accept(activity: Activity, result: Int, data: Intent?) {
        if (result != Activity.RESULT_OK) return
        val uri = data?.data ?: return
        if (!DocumentsContract.isDocumentUri(activity, uri)) return
        val resolver = activity.contentResolver
        val prefs = activity.getSharedPreferences(PREF, Context.MODE_PRIVATE)
        val previous = prefs.getString(KEY, null)
        resolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
        check(prefs.edit().putString(KEY, uri.toString()).commit())
        if (previous != null && previous != uri.toString()) runCatching {
            resolver.releasePersistableUriPermission(Uri.parse(previous), Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
    }

    private fun eligible(context: Context): Uri? {
        val saved = context.getSharedPreferences(PREF, Context.MODE_PRIVATE).getString(KEY, null) ?: return null
        val uri = Uri.parse(saved)
        if (uri.scheme != "content" || !DocumentsContract.isDocumentUri(context, uri)) return null
        return uri.takeIf { context.contentResolver.persistedUriPermissions.any { grant ->
            grant.isReadPermission && grant.uri == uri
        } }
    }

    fun available(context: Context) = eligible(context) != null

    fun read(context: Context, args: JSONObject): JSONObject {
        args.exact("root","entry")
        val source = if (args.text("root") == "tree") TreeBridge.file(context, args.text("entry"))
        else {
            require(args.text("root") == "selected" && args.text("entry") == "text")
            requireNotNull(eligible(context))
        }
        val resolver = context.contentResolver
        require(resolver.getType(source) == "text/plain")
        val content = requireNotNull(resolver.openInputStream(source)).use { stream ->
            val buffer = ByteArray(32769)
            var total = 0
            while (total < buffer.size) {
                val count = stream.read(buffer, total, buffer.size - total)
                if (count < 0) break
                require(count > 0)
                total += count
            }
            require(total in 1..32768)
            buffer.copyOf(total)
        }
        val text = Charsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
            .decode(ByteBuffer.wrap(content)).toString().take(2048)
        require(text.isNotBlank() && !text.contains('\u0000') &&
            !Regex("password|otp|api.?key|private key|credential|bearer", RegexOption.IGNORE_CASE).containsMatchIn(text))
        val revision = MessageDigest.getInstance("SHA-256").digest(content)
            .joinToString("") { "%02x".format(it.toInt() and 255) }
        return JSONObject().put("tool", "file.read").put("text", text).put("revision", revision)
    }
}
