package dev.ave.ave_mobile

import android.app.Activity
import android.app.AlertDialog
import org.json.JSONObject
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.provider.Settings
import kotlin.random.Random

class NodeService : Service() {
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var transport: NodeTransport? = null
    private var dot: OverlayDot? = null
    @Volatile private var enabled = false
    private var attempt = 0
    private var connectionGeneration = 0
    private val credentialExecutor = java.util.concurrent.Executors.newSingleThreadExecutor()
    private var network: NetworkWatch? = null
    private val reconnectOnPath = Runnable { if (enabled) connect() }
    private var ledger: NodeLedger? = null
    private var pending: ReviewedDraft? = null
    private var dialog: AlertDialog? = null
    private val lock = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) = pause()
    }

    companion object {
        private const val CHANNEL = "ave-node"
        private const val NOTICE = 4001
        var active: NodeService? = null
            private set
        val listeners = mutableSetOf<() -> Unit>()
        private var state = "stopped"
        private var seq = 0

        fun snapshot(context: Context): Map<String, Any?> {
            val grant = Settings.canDrawOverlays(context)
            return mapOf("seq" to seq, "state" to state,
                "overlay" to if (!grant) "needs_grant" else if (active?.dot != null) "visible" else "off",
                "grants" to mapOf("overlay" to grant, "contacts" to canReadContacts(context), "file" to FileBridge.available(context),
                    "tree" to TreeBridge.available(context), "notifications" to NotificationBridge.available(context),
                    "accessibility" to AccessibilityBridge.available(context)),
                "error" to if (state == "error") "Executor connection unavailable" else null)
        }

        private fun publish(next: String) {
            state = next
            seq++
            listeners.toList().forEach { it() }
        }
    }

    override fun onCreate() {
        super.onCreate()
        active = this
        network = NetworkWatch(this) {
            main.removeCallbacks(reconnectOnPath)
            main.postDelayed(reconnectOnPath, 500)
        }.also { it.start() }
        if (Build.VERSION.SDK_INT >= 26) {
            getSystemService(NotificationManager::class.java).createNotificationChannel(
                NotificationChannel(CHANNEL, "AVE execution node", NotificationManager.IMPORTANCE_LOW))
        }
        val filter = IntentFilter(Intent.ACTION_SCREEN_OFF)
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(lock, filter, RECEIVER_NOT_EXPORTED)
        else registerReceiver(lock, filter)
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun action(name: String, code: Int): PendingIntent = PendingIntent.getService(
        this, code, Intent(this, NodeService::class.java).setAction(name),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)

    private fun notification(): Notification {
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL)
                      else @Suppress("DEPRECATION") Notification.Builder(this)
        return builder.setSmallIcon(android.R.drawable.ic_menu_manage)
            .setContentTitle("AVE device node").setContentText(if (enabled) "Execution session active" else "Execution paused")
            .setVisibility(Notification.VISIBILITY_PRIVATE).setOngoing(true)
            .addAction(Notification.Action.Builder(null, "Pause", action("pause", 1)).build())
            .addAction(Notification.Action.Builder(null, "Stop", action("stop", 2)).build()).build()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            "pause" -> pause()
            "stop" -> { pause(); stopSelf() }
            "start" -> {
                if (!enabled) {
                    enabled = true
                    startForeground(NOTICE, notification())
                    connect()
                }
            }
            else -> stopSelf()
        }
        return START_NOT_STICKY
    }

    private fun connect(rejected: String? = null) {
        if (!enabled) return
        val generation = ++connectionGeneration
        transport?.close()
        transport = null
        credentialExecutor.execute {
            val result = runCatching {
                val broker = PairingBroker.get(this, "node")
                if (broker.exists()) broker.credentials(force = rejected != null, rejected = rejected)?.let {
                    NodeCredentials.parse(it.getValue("origin"), it.getValue("token"))
                } else NodeCredentials.read(this)
            }
            main.post {
                if (!enabled || generation != connectionGeneration) return@post
                val credentials = result.getOrNull()
                if (credentials != null) begin(credentials, rejected != null)
                else if (!PairingBroker.get(this, "node").exists() || (result.exceptionOrNull() as? PairingFailure)?.status == 403) {
                    pause()
                    publish("error")
                } else retryConnection()
            }
        }
    }

    private fun retryConnection() {
        val generation = connectionGeneration
        val ceiling = minOf(30_000L, 1_000L shl minOf(attempt++, 5))
        main.postDelayed({ if (enabled && generation == connectionGeneration && transport == null) connect() },
            Random.nextLong(ceiling + 1))
    }

    private fun begin(credentials: NodeCredentials, renewed: Boolean) {
        transport?.close()
        val next = NodeTransport(credentials)
        transport = next
        publish("starting")
        ledger?.close()
        ledger = NodeLedger(this, credentials.device)
        val binding = runCatching { DraftBinding.read(this) }.getOrNull()
        val tools = buildList {
            if (binding != null) {
                add("message.send")
                if (canReadContacts(this@NodeService)) add("contacts.lookup")
            }
            if (FileBridge.available(this@NodeService) || TreeBridge.available(this@NodeService)) add("file.read")
            if (TreeBridge.available(this@NodeService)) add("file.list")
            if (NotificationBridge.available(this@NodeService)) add("notification.list")
            if (AccessibilityBridge.available(this@NodeService)) addAll(listOf("accessibility.inspect", "accessibility.act"))
        }
        next.connect(tools, { status ->
            main.post {
                if (!enabled || transport !== next) return@post
                publish(if (status == "running") status else "error")
                if (status == "running") {
                    heartbeat(next)
                    main.postDelayed({ if (transport === next) attempt = 0 }, 30_000)
                }
                else {
                    transport = null
                    clearDraft()
                    next.close()
                    when {
                        status == "forbidden" -> { pause(); publish("error") }
                        status == "unauthenticated" && !renewed && PairingBroker.get(this, "node").exists() -> connect(credentials.token)
                        else -> retryConnection()
                    }
                }
                refreshOverlay()
            }
        }, { body ->
            main.post {
                if (enabled && transport === next) {
                    runCatching { receive(body, credentials.device, binding, next) }
                        .onFailure { next.close(); pause(); publish("error") }
                }
            }
        })
    }

    private fun receive(body: String, device: String, binding: DraftBinding?, connection: NodeTransport) {
        val frame = strictObject(body)
        frame.exact("v","type","payload")
        require(frame.get("v") == 1L)
        val payload = frame.getJSONObject("payload")
        when (frame.text("type")) {
            "lookup" -> {
                payload.exact("effect_id","digest")
                val effect = identifier(payload.text("effect_id"))
                val digest = hash(payload.text("digest"))
                val state = requireNotNull(ledger).lookup(effect, digest)
                connection.send("receipt", JSONObject().put("effect_id", effect).put("digest", digest)
                    .put("state", state).put("outcome", if (state == "applied") requireNotNull(ledger).outcome(effect, digest) else JSONObject.NULL))
            }
            "dispatch" -> {
                val tool = payload.getJSONObject("call").text("tool")
                if (tool in setOf("contacts.lookup", "file.read", "file.list", "notification.list",
                    "accessibility.inspect", "accessibility.act")) {
                    readScoped(payload, device, binding, connection)
                    return
                }
                val draft = ReviewedDraft.from(payload, device, requireNotNull(binding))
                if (pending != null || !draft.eligible()) {
                    respond(connection, draft, "unavailable")
                    return
                }
                when (requireNotNull(ledger).lookup(draft.effect, draft.digest)) {
                    "applied" -> respond(connection, draft, "ok")
                    "unknown" -> respond(connection, draft, "unknown")
                    else -> requestPreview(draft, connection)
                }
            }
            else -> error("Unexpected node message")
        }
    }

    private fun readScoped(payload: JSONObject, device: String, binding: DraftBinding?, connection: NodeTransport) {
        payload.exact("job_id","step_no","effect_id","lease_id","digest","expires_at","call","binding")
        verifyDispatch(payload, device)
        val call = payload.getJSONObject("call")
        val args = call.getJSONObject("args")
        val tool = call.text("tool")
        val job = identifier(payload.text("job_id"))
        val effect = identifier(payload.text("effect_id"))
        val lease = identifier(payload.text("lease_id"))
        val digest = hash(payload.text("digest"))
        val stamp = payload.text("expires_at")
        require(stamp.matches(Regex("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d{1,6})?Z")))
        val parser = java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", java.util.Locale.ROOT).apply {
            timeZone = java.util.TimeZone.getTimeZone("UTC")
            isLenient = false
        }
        val deadline = requireNotNull(parser.parse(stamp.take(19) + "Z")).time
        connection.authorize(job, effect, lease, digest) { granted ->
            val resources = payload.getJSONObject("binding").getJSONObject("resources")
            if (tool.startsWith("accessibility.")) {
                main.post {
                    if (!enabled || transport !== connection) return@post
                    val status = runCatching {
                        require(granted && System.currentTimeMillis() < deadline)
                        val pkg = resources.text("package")
                        val control = resources.text("resource_id")
                        if (tool == "accessibility.inspect") {
                            args.exact("app","control")
                            "ok" to AccessibilityBridge.inspect(pkg, control, args.text("control"))
                        } else {
                            args.exact("app","control","operation","value")
                            val journal = requireNotNull(ledger)
                            val previous = journal.lookup(effect, digest)
                            if (previous == "unknown") "unknown" to null
                            else {
                                if (previous == "absent") {
                                    require(journal.start(effect, digest))
                                    if (!AccessibilityBridge.act(pkg, control, args.text("operation"),
                                            if (args.isNull("value")) null else args.text("value"))) {
                                        error("Control action unavailable")
                                    }
                                    journal.finish(effect, digest, "applied")
                                }
                                "ok" to JSONObject().put("tool", tool).put("outcome", "applied")
                            }
                        }
                    }.getOrElse { (if (tool == "accessibility.act") "unknown" else "unavailable") to null }
                    connection.send("result", JSONObject().put("effect_id", effect).put("digest", digest)
                        .put("status", status.first).put("data", status.second ?: JSONObject.NULL))
                }
                return@authorize
            }
            val data = if (granted && enabled && transport === connection && System.currentTimeMillis() < deadline) runCatching {
                when (tool) {
                    "file.read" -> FileBridge.read(this, args)
                    "file.list" -> {
                        args.exact("root","entry")
                        require(args.text("root") == "tree")
                        TreeBridge.list(this, args.text("entry"))
                    }
                    "notification.list" -> {
                        args.exact("app")
                        NotificationBridge.read(this, args.text("app"), resources.text("package"))
                    }
                    "contacts.lookup" -> {
                        args.exact("query","channel")
                        require(args.text("channel") in setOf("sms", "whatsapp"))
                        JSONObject().put("tool", tool).put("items",
                            lookupSelectedContact(this, requireNotNull(binding), args.text("query")))
                    }
                    else -> error("Unavailable local read")
                }
            }.getOrNull() else null
            main.post {
                if (!enabled || transport !== connection) return@post
                connection.send("result", JSONObject().put("effect_id", effect).put("digest", digest)
                    .put("status", if (data == null) "unavailable" else "ok").put("data", data ?: JSONObject.NULL))
            }
        }
    }

    private fun requestPreview(draft: ReviewedDraft, connection: NodeTransport) {
        pending = draft
        val open = PendingIntent.getActivity(this, 4,
            Intent(this, MainActivity::class.java).setAction("ave.review.draft")
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL)
                      else @Suppress("DEPRECATION") Notification.Builder(this)
        getSystemService(NotificationManager::class.java).notify(NOTICE + 1, builder
            .setSmallIcon(android.R.drawable.ic_dialog_email).setContentTitle("Open reviewed draft")
            .setContentText("Open AVE to check the recipient and message")
            .setVisibility(Notification.VISIBILITY_SECRET).setContentIntent(open).setAutoCancel(true).build())
        main.postDelayed({
            if (pending === draft) {
                clearDraft()
                respond(connection, draft, "unavailable")
            }
        }, maxOf(0, draft.expiry - System.currentTimeMillis()))
    }

    internal fun openDraft(activity: Activity) {
        val draft = pending ?: return
        val connection = transport ?: return
        if (!enabled || !draft.eligible() || dialog != null) return
        dialog = draft.preview(activity) { accepted ->
            dialog = null
            if (!accepted) {
                clearDraft()
                respond(connection, draft, "blocked")
            } else connection.authorize(draft) { granted ->
                main.post {
                    if (!enabled || transport !== connection || pending !== draft) return@post
                    clearDraft()
                    if (!granted || !draft.eligible() || activity.isFinishing ||
                        getSystemService(android.app.KeyguardManager::class.java).isDeviceLocked) {
                        respond(connection, draft, "blocked")
                        return@post
                    }
                    val intent = draft.composer(activity)
                    if (intent == null) {
                        respond(connection, draft, "unavailable")
                        return@post
                    }
                    val sent = runCatching {
                        val log = requireNotNull(ledger)
                        check(log.start(draft.effect, draft.digest))
                        activity.startActivity(intent)
                        log.finish(draft.effect, draft.digest)
                    }.isSuccess
                    respond(connection, draft, if (sent) "ok" else "unknown")
                }
            }
        }
    }

    private fun respond(connection: NodeTransport, draft: ReviewedDraft, status: String) {
        if (transport !== connection || !enabled) return
        val data = if (status == "ok") JSONObject().put("tool", "message.send").put("outcome", "handed_off")
                   else JSONObject.NULL
        connection.send("result", JSONObject().put("effect_id", draft.effect).put("digest", draft.digest)
            .put("status", status).put("data", data))
    }

    private fun clearDraft() {
        pending = null
        dialog?.dismiss()
        dialog = null
        getSystemService(NotificationManager::class.java).cancel(NOTICE + 1)
    }

    private fun heartbeat(current: NodeTransport) {
        if (!enabled || transport !== current) return
        if (PairingBroker.get(this, "node").exists() && current.expiresSoon()) {
            connect()
            return
        }
        current.heartbeat { code -> main.post {
            if (transport === current) {
                if (code == 403) { pause(); publish("error") }
                else if (code == 401) connect(current.accessToken())
            }
        } }
        main.postDelayed({ heartbeat(current) }, 15_000L)
    }

    fun refreshOverlay() {
        if (enabled && Settings.canDrawOverlays(this)) {
            if (dot == null) dot = runCatching { OverlayDot(this, ::pause) }.getOrNull()
        } else {
            dot?.close()
            dot = null
        }
        publish(state)
    }

    fun pause() {
        enabled = false
        connectionGeneration++
        main.removeCallbacksAndMessages(null)
        clearDraft()
        ledger?.close()
        ledger = null
        transport?.close()
        transport = null
        dot?.close()
        dot = null
        publish("paused")
        getSystemService(NotificationManager::class.java).notify(NOTICE, notification())
    }

    override fun onDestroy() {
        pause()
        network?.close()
        credentialExecutor.shutdownNow()
        unregisterReceiver(lock)
        active = null
        publish("stopped")
        if (Build.VERSION.SDK_INT >= 24) stopForeground(STOP_FOREGROUND_REMOVE)
        else @Suppress("DEPRECATION") stopForeground(true)
        super.onDestroy()
    }
}
