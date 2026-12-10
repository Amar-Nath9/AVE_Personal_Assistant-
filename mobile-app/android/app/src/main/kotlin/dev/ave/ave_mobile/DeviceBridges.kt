package dev.ave.ave_mobile

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.provider.ContactsContract
import android.net.Uri
import android.provider.Telephony
import android.util.JsonReader
import android.util.JsonToken
import org.json.JSONArray
import org.json.JSONObject
import java.io.StringReader
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone
import java.util.UUID

internal fun canReadContacts(context: Context): Boolean =
    context.checkSelfPermission(android.Manifest.permission.READ_CONTACTS) == PackageManager.PERMISSION_GRANTED

internal fun lookupSelectedContact(context: Context, binding: DraftBinding, query: String): JSONArray {
    require(canReadContacts(context) && query.isNotBlank() && query.length <= 160)
    val source = Uri.withAppendedPath(ContactsContract.PhoneLookup.CONTENT_FILTER_URI, Uri.encode(binding.number))
    val label = context.contentResolver.query(source,
        arrayOf(ContactsContract.PhoneLookup.DISPLAY_NAME), null, null, null)?.use { cursor ->
        val labels = mutableSetOf<String>()
        while (cursor.moveToNext() && labels.size < 2) labels.add(cursor.getString(0).take(160))
        labels.singleOrNull()
    }
    val result = JSONArray()
    if (label != null && (label.startsWith(query, true) || binding.alias.startsWith(query, true))) {
        result.put(JSONObject().put("ref", binding.alias).put("label", label)
            .put("masked", "Ending " + binding.number.takeLast(4)).put("revision", binding.revision))
    }
    return result
}

internal fun strictObject(raw: String): JSONObject {
    require(raw.toByteArray(Charsets.UTF_8).size <= 65536)
    fun value(reader: JsonReader, depth: Int): Any {
        require(depth < 12)
        return when (reader.peek()) {
            JsonToken.BEGIN_OBJECT -> {
                val obj = JSONObject()
                reader.beginObject()
                while (reader.hasNext()) {
                    val name = reader.nextName()
                    require(!obj.has(name))
                    obj.put(name, value(reader, depth + 1))
                }
                reader.endObject()
                obj
            }
            JsonToken.BEGIN_ARRAY -> {
                val array = JSONArray()
                reader.beginArray()
                while (reader.hasNext()) array.put(value(reader, depth + 1))
                reader.endArray()
                array
            }
            JsonToken.STRING -> reader.nextString()
            JsonToken.NUMBER -> reader.nextString().toLong()
            JsonToken.BOOLEAN -> reader.nextBoolean()
            JsonToken.NULL -> { reader.nextNull(); JSONObject.NULL }
            else -> error("Malformed JSON")
        }
    }
    return JsonReader(StringReader(raw)).use { reader ->
        val obj = value(reader, 0) as JSONObject
        require(reader.peek() == JsonToken.END_DOCUMENT)
        obj
    }
}

internal fun canonical(value: Any): String = when (value) {
    JSONObject.NULL -> "null"
    is JSONObject -> value.keys().asSequence().sorted().joinToString(",", "{", "}") {
        canonical(it) + ":" + canonical(value.get(it))
    }
    is String -> buildString {
        append('"')
        for (char in value) {
            when (char) {
                '"' -> append("\\\"")
                '\\' -> append("\\\\")
                '\b' -> append("\\b")
                '\u000c' -> append("\\f")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                else -> if (char.code < 32) append("\\u%04x".format(Locale.ROOT, char.code)) else append(char)
            }
        }
        append('"')
    }
    is Long, is Boolean -> value.toString()
    else -> error("Unsupported digest value")
}

internal fun verifyDispatch(payload: JSONObject, device: String) {
    val binding = payload.getJSONObject("binding")
    val call = payload.getJSONObject("call")
    require(binding.text("target_device_id") == device)
    val action = JSONObject().put("job_id", payload.text("job_id")).put("step_no", payload.get("step_no"))
        .put("target_device_id", device).put("approver_device_id", binding.text("approver_device_id"))
        .put("resolved_resources", binding.getJSONObject("resources"))
        .put("registry_digest", binding.text("registry_digest")).put("tool", call.text("tool"))
        .put("args", call.getJSONObject("args"))
    val digest = MessageDigest.getInstance("SHA-256").digest(canonical(action).toByteArray(Charsets.UTF_8))
    require(digest.joinToString("") { "%02x".format(Locale.ROOT, it.toInt() and 255) } == payload.text("digest"))
}

internal fun JSONObject.exact(vararg names: String) {
    require(keys().asSequence().toSet() == names.toSet())
}

internal fun JSONObject.text(key: String): String = get(key) as String

internal fun identifier(value: String): String = value.also {
    require(UUID.fromString(it).toString() == it)
}

internal fun hash(value: String): String = value.also {
    require(it.matches(Regex("[0-9a-f]{64}")))
}

internal data class DraftBinding(val alias: String, val number: String, val revision: String) {
    init {
        require(alias.matches(Regex("[a-z0-9_-]{1,64}")))
        require(number.matches(Regex("\\+[1-9][0-9]{7,14}")))
        hash(revision)
    }

    companion object {
        fun read(context: Context): DraftBinding? {
            val p = context.getSharedPreferences("ave.draft.scope", Context.MODE_PRIVATE)
            return p.getString("alias", null)?.let {
                DraftBinding(it, requireNotNull(p.getString("number", null)), requireNotNull(p.getString("revision", null)))
            }
        }

        fun save(context: Context, binding: DraftBinding) {
            check(context.getSharedPreferences("ave.draft.scope", Context.MODE_PRIVATE).edit()
                .putString("alias", binding.alias).putString("number", binding.number)
                .putString("revision", binding.revision).commit())
        }
    }
}

internal data class ReviewedDraft(val job: String, val effect: String, val digest: String,
    val lease: String, val expiry: Long, val channel: String, val number: String, val body: String) {

    fun eligible(): Boolean = System.currentTimeMillis() < expiry

    fun preview(activity: Activity, callback: (Boolean) -> Unit): AlertDialog =
        AlertDialog.Builder(activity).setTitle("Open reviewed $channel draft")
            .setMessage("$number\n\n$body")
            .setPositiveButton("Open draft") { _, _ -> callback(true) }
            .setNegativeButton("Cancel") { _, _ -> callback(false) }
            .setOnCancelListener { callback(false) }.show()

    fun composer(context: Context): Intent? {
        val intent = if (channel == "sms") {
            val pkg = Telephony.Sms.getDefaultSmsPackage(context) ?: return null
            Intent(Intent.ACTION_SENDTO, Uri.fromParts("smsto", number, null))
                .setPackage(pkg).putExtra("sms_body", body)
        } else {
            val uri = Uri.Builder().scheme("https").authority("api.whatsapp.com").path("/send")
                .appendQueryParameter("phone", number.drop(1)).appendQueryParameter("text", body).build()
            Intent(Intent.ACTION_VIEW, uri).setPackage("com.whatsapp")
        }
        return intent.takeIf { it.resolveActivity(context.packageManager) != null }
    }

    companion object {
        fun from(payload: JSONObject, device: String, local: DraftBinding): ReviewedDraft {
            payload.exact("job_id","step_no","effect_id","lease_id","digest","expires_at","call","binding")
            require((payload.get("step_no") as Long) in 0..7)
            verifyDispatch(payload, device)
            val call = payload.getJSONObject("call")
            call.exact("tool", "args")
            require(call.text("tool") == "message.send")
            val args = call.getJSONObject("args")
            args.exact("channel","recipient","revision","body","subject")
            val binding = payload.getJSONObject("binding")
            binding.exact("target_device_id","approver_device_id","resources","registry_digest")
            require(binding.text("target_device_id") == device)
            identifier(binding.text("approver_device_id"))
            hash(binding.text("registry_digest"))
            val resources = binding.getJSONObject("resources")
            val channel = args.text("channel")
            val number = resources.text("destination")
            require(channel in setOf("sms", "whatsapp") && resources.text("channel") == channel)
            require(number == local.number && args.text("recipient") == local.alias && args.text("revision") == local.revision && args.isNull("subject"))
            val body = args.text("body")
            require(body.isNotBlank() && body.codePointCount(0,body.length) <= 2048 &&
                !Regex("bank|checkout|payment|credential|password|brokerage|trading|finance|login|oauth|upi|otp", RegexOption.IGNORE_CASE).containsMatchIn(body))
            val raw = payload.text("expires_at")
            require(raw.matches(Regex("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d{1,6})?Z")))
            val parser = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.ROOT).apply {
                timeZone = TimeZone.getTimeZone("UTC"); isLenient = false
            }
            val expiry = requireNotNull(parser.parse(raw.take(19) + "Z")).time
            return ReviewedDraft(identifier(payload.text("job_id")), identifier(payload.text("effect_id")),
                hash(payload.text("digest")), identifier(payload.text("lease_id")), expiry, channel, number, body)
        }
    }
}
