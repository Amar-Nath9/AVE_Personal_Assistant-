package dev.ave.ave_mobile

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone
import java.util.UUID
import java.util.concurrent.Executors
import kotlin.random.Random

class ApprovalAlertService : Service() {
    private val main = Handler(Looper.getMainLooper())
    private val executor = Executors.newSingleThreadExecutor()
    private val active = mutableMapOf<String, Runnable>()
    private val notified = linkedSetOf<String>()
    private var socket: WebSocket? = null
    private var generation = 0
    private var enabled = false
    private var attempt = 0
    private var sequence = 0L
    private var retry: Runnable? = null
    private var renew: Runnable? = null
    private var connectivity: NetworkWatch? = null
    private val manager get() = getSystemService(NotificationManager::class.java)

    companion object {
        const val REVIEW = "ave.review.approval"
        const val EXTRA = "approval_id"
        internal const val STOP = "ave.approval.stop"
        private const val STATUS = 4100
        private const val STATUS_CHANNEL = "ave-approval-connection"
        private const val CARD_CHANNEL = "ave-approvals"
        @Volatile internal var running = false

        internal fun remaining(server: String, expiry: String): Long {
            fun stamp(raw: String): Long {
                val match = Regex("^(\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2})(?:\\.(\\d{1,6}))?(?:Z|\\+00:00)$")
                    .matchEntire(raw) ?: error("Invalid approval clock")
                val parser = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.ROOT)
                parser.timeZone = TimeZone.getTimeZone("UTC")
                parser.isLenient = false
                return requireNotNull(parser.parse(match.groupValues[1] + "." +
                    match.groupValues[2].padEnd(3, '0').take(3) + "Z")).time
            }
            return (stamp(expiry) - stamp(server)).coerceIn(0, 60_000)
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun notification(channel: String): Notification.Builder =
        if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, channel)
        else @Suppress("DEPRECATION") Notification.Builder(this)

    override fun onCreate() {
        super.onCreate()
        if (Build.VERSION.SDK_INT >= 26) {
            manager.createNotificationChannel(NotificationChannel(STATUS_CHANNEL, "AVE approval connection", NotificationManager.IMPORTANCE_LOW))
            manager.createNotificationChannel(NotificationChannel(CARD_CHANNEL, "AVE approvals", NotificationManager.IMPORTANCE_HIGH))
        }
        connectivity = NetworkWatch(this) { main.post { if (enabled) schedule(500, replace = true) } }
        connectivity?.start()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == STOP || !PairingBroker.get(this, "client").exists()) {
            stopSelf()
            return START_NOT_STICKY
        }
        val stop = PendingIntent.getService(this, 0, Intent(this, ApprovalAlertService::class.java).setAction(STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        startForeground(STATUS, notification(STATUS_CHANNEL).setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("AVE approval alerts").setOngoing(true)
            .addAction(Notification.Action.Builder(null, "Stop", stop).build()).build())
        if (!enabled) {
            enabled = true
            running = true
            connect()
        }
        return START_NOT_STICKY
    }

    private fun schedule(delay: Long, replace: Boolean) {
        if (!enabled) return
        if (retry != null && !replace) return
        retry?.let(main::removeCallbacks)
        retry = Runnable { retry = null; if (enabled) connect() }.also { main.postDelayed(it, delay) }
    }

    private fun backoff() {
        val limit = minOf(30_000L, 1_000L shl minOf(attempt++, 5))
        schedule(Random.nextLong(limit + 1), replace = false)
    }

    private fun connect(rejected: String? = null) {
        val epoch = ++generation
        renew?.let(main::removeCallbacks)
        socket?.cancel()
        socket = null
        sequence = 0
        executor.execute {
            val result = runCatching { PairingBroker.get(this, "client").credentials(force = rejected != null, rejected = rejected) }
            main.post {
                if (!enabled || epoch != generation) return@post
                val grant = result.getOrNull()
                if (grant == null) {
                    if ((result.exceptionOrNull() as? PairingFailure)?.status == 403) stopSelf() else backoff()
                    return@post
                }
                val token = grant.getValue("token")
                val request = PairingBroker.nonceHeaders(Request.Builder()
                    .url(grant.getValue("origin") + "/v1/approvals/ws"))
                    .header("Authorization", "Bearer $token")
                    .header("Sec-WebSocket-Protocol", "ave.alerts.v1").build()
                socket = PairingBroker.client.newWebSocket(request, object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        if (response.header("Sec-WebSocket-Protocol") != "ave.alerts.v1") {
                            webSocket.cancel()
                            main.post { if (epoch == generation) backoff() }
                        }
                    }
                    override fun onMessage(webSocket: WebSocket, text: String) {
                        main.post {
                            if (epoch == generation && enabled) {
                                runCatching { applySnapshot(text) }.onFailure { webSocket.cancel(); backoff() }
                            }
                        }
                    }
                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        webSocket.close(code, null)
                        main.post { if (epoch == generation) backoff() }
                    }
                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                        val status = response?.code
                        response?.close()
                        main.post {
                            if (epoch != generation || !enabled) return@post
                            when {
                                status == 403 -> stopSelf()
                                status == 401 && rejected == null -> connect(token)
                                else -> backoff()
                            }
                        }
                    }
                })
                val renewIn = (grant.getValue("refreshAt").toLong() * 1000 - System.currentTimeMillis())
                    .coerceAtLeast(15_000L)
                renew = Runnable { if (enabled && epoch == generation) connect() }
                    .also { main.postDelayed(it, renewIn) }
            }
        }
    }

    private fun applySnapshot(raw: String) {
        val view = strictObject(raw)
        require(view.keys().asSequence().toSet() == setOf("v", "seq", "server_time", "pending"))
        require(view.getInt("v") == 1 && view.getLong("seq") == sequence + 1)
        val cards = view.getJSONArray("pending")
        require(cards.length() <= 64)
        val incoming = (0 until cards.length()).associate { index ->
            val card = cards.getJSONObject(index)
            require(card.keys().asSequence().toSet() == setOf("approval_id", "expires_at"))
            val id = card.getString("approval_id")
            require(UUID.fromString(id).let { it.version() == 4 && it.toString() == id })
            id to remaining(view.getString("server_time"), card.getString("expires_at"))
        }
        require(incoming.size == cards.length())
        sequence++
        if (sequence >= 3) attempt = 0
        active.keys.toList().filter { incoming[it] == null || incoming[it] == 0L }.forEach(::remove)
        incoming.filterValues { it > 0 }.forEach { (id, ttl) ->
            if (id !in notified) show(id, ttl)
        }
    }

    private fun show(id: String, ttl: Long) {
        val review = Intent(this, MainActivity::class.java).setAction(REVIEW)
            .setData(android.net.Uri.parse("ave://approval/$id")).putExtra(EXTRA, id)
        val open = PendingIntent.getActivity(this, 0, review, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notice = notification(CARD_CHANNEL).setSmallIcon(android.R.drawable.ic_dialog_alert)
            .setContentTitle("AVE approval requested").setContentText("Open AVE to review before it expires.")
            .setVisibility(Notification.VISIBILITY_SECRET).setContentIntent(open).setAutoCancel(true)
        if (Build.VERSION.SDK_INT >= 26) notice.setTimeoutAfter(ttl)
        else @Suppress("DEPRECATION") notice.setPriority(Notification.PRIORITY_HIGH)
        manager.notify(id, STATUS, notice.build())
        notified.add(id)
        if (notified.size > 256) notified.remove(notified.first())
        active[id] = Runnable { remove(id) }.also { main.postDelayed(it, ttl) }
    }

    private fun remove(id: String) {
        active.remove(id)?.let(main::removeCallbacks)
        manager.cancel(id, STATUS)
    }

    override fun onDestroy() {
        enabled = false
        running = false
        generation++
        socket?.cancel()
        main.removeCallbacksAndMessages(null)
        active.keys.toList().forEach(::remove)
        connectivity?.close()
        executor.shutdownNow()
        if (Build.VERSION.SDK_INT >= 24) stopForeground(STOP_FOREGROUND_REMOVE)
        else @Suppress("DEPRECATION") stopForeground(true)
        super.onDestroy()
    }
}
