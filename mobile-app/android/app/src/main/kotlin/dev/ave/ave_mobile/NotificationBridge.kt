package dev.ave.ave_mobile

import android.app.Notification
import android.content.Context
import android.service.notification.NotificationListenerService
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

internal val protectedSurface = Regex("bank|checkout|payment|credential|password|brokerage|trading|finance|login|oauth|upi|authenticat|permission|settings|systemui|wallet|autofill|launcher", RegexOption.IGNORE_CASE)

internal object AndroidScope {
    fun configured(context: Context, key: String): String? =
        context.getSharedPreferences("ave.android.scopes", Context.MODE_PRIVATE).getString(key, null)

    fun save(context: Context, kind: String, packageName: String) {
        require(kind in setOf("notifications", "accessibility"))
        require(packageName.matches(Regex("[a-zA-Z0-9_]+(?:\\.[a-zA-Z0-9_]+)+")) &&
            !protectedSurface.containsMatchIn(packageName) && !packageName.startsWith("com.android.") &&
            packageName != context.packageName)
        check(context.getSharedPreferences("ave.android.scopes", Context.MODE_PRIVATE)
            .edit().putString(kind, packageName).commit())
    }
}

class NotificationBridge : NotificationListenerService() {
    override fun onListenerConnected() { connected = this }
    override fun onListenerDisconnected() { if (connected === this) connected = null }
    override fun onDestroy() {
        if (connected === this) connected = null
        super.onDestroy()
    }

    companion object {
        @Volatile private var connected: NotificationBridge? = null
        private val categories = setOf("event", "reminder", "progress", "status")

        internal fun available(context: Context) =
            connected != null && AndroidScope.configured(context, "notifications") != null

        internal fun read(context: Context, alias: String, expected: String): JSONObject {
            val listener = requireNotNull(connected)
            require(AndroidScope.configured(context, "notifications") == expected)
            require(!protectedSurface.containsMatchIn(expected))
            val date = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.ROOT).apply {
                timeZone = TimeZone.getTimeZone("UTC")
            }
            val data = JSONArray()
            listener.activeNotifications.orEmpty().asSequence()
                .filter { it.packageName == expected && it.notification.category in categories &&
                    it.notification.visibility == Notification.VISIBILITY_PUBLIC }
                .sortedByDescending { it.postTime }.take(8).forEach {
                    data.put(JSONObject().put("app", alias).put("category", it.notification.category)
                        .put("at", date.format(Date(it.postTime))))
                }
            return JSONObject().put("tool", "notification.list").put("items", data)
        }
    }
}
