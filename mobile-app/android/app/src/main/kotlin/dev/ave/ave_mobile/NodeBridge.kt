package dev.ave.ave_mobile

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel

class NodeBridge(private val activity: Activity, messenger: BinaryMessenger) : EventChannel.StreamHandler {
    private val methods = MethodChannel(messenger, "dev.ave/node/methods.v1")
    private val events = EventChannel(messenger, "dev.ave/node/events.v1")
    private val clipboard = ClipboardBridge(activity)
    private var sink: EventChannel.EventSink? = null
    private val changed: () -> Unit = { sink?.success(NodeService.snapshot(activity)) }

    init {
        methods.setMethodCallHandler { call, result ->
            try {
                when (call.method) {
                    "configure" -> {
                        val origin = requireNotNull(call.argument<String>("origin"))
                        val token = requireNotNull(call.argument<String>("token"))
                        NodeCredentials.save(activity, origin, token)
                        activity.stopService(Intent(activity, NodeService::class.java))
                        result.success(null)
                        return@setMethodCallHandler
                    }
                    "configureClipboard" -> {
                        clipboard.configure(requireNotNull(call.argument("key_id")), requireNotNull(call.argument("src")),
                            requireNotNull(call.argument("dst")), requireNotNull(call.argument("key")),
                            requireNotNull(call.argument("phrase")))
                    }
                    "shareClipboard" -> {
                        clipboard.share { shared ->
                            if (shared) result.success(NodeService.snapshot(activity))
                            else result.error("unavailable", "Clipboard share unavailable", null)
                        }
                        return@setMethodCallHandler
                    }
                    "previewClipboard" -> {
                        clipboard.fetch(result::success)
                        return@setMethodCallHandler
                    }
                    "acceptClipboard" -> clipboard.accept()
                    "selectTextDocument" -> FileBridge.select(activity)
                    "selectFileTree" -> TreeBridge.select(activity)
                    "configureAppScope" -> {
                        AndroidScope.save(activity, requireNotNull(call.argument("kind")), requireNotNull(call.argument("package")))
                        AccessibilityBridge.refreshScope()
                        NodeService.active?.pause()
                    }
                    "browseFileTree" -> {
                        require(activity.hasWindowFocus())
                        val ref = (call.arguments as? String) ?: "root"
                        Thread {
                            val entries = runCatching { TreeBridge.list(activity, ref).getJSONArray("entries").toString() }
                            activity.runOnUiThread {
                                if (entries.isSuccess && activity.hasWindowFocus()) result.success(entries.getOrThrow())
                                else result.error("unavailable", "Document tree unavailable", null)
                            }
                        }.start()
                        return@setMethodCallHandler
                    }
                    "configureDraft" -> {
                        DraftBinding.save(activity, DraftBinding(requireNotNull(call.argument<String>("alias")),
                            requireNotNull(call.argument<String>("number")), requireNotNull(call.argument<String>("revision"))))
                        NodeService.active?.pause()
                    }
                    "start", "resume" -> {
                        if (Build.VERSION.SDK_INT >= 33 &&
                            activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                            activity.requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 7401)
                        } else {
                            requireNotNull(NodeCredentials.read(activity))
                            val service = Intent(activity, NodeService::class.java).setAction("start")
                            if (Build.VERSION.SDK_INT >= 26) activity.startForegroundService(service)
                            else activity.startService(service)
                        }
                    }
                    "pause" -> NodeService.active?.pause()
                    "stop" -> {
                        NodeService.active?.pause()
                        activity.stopService(Intent(activity, NodeService::class.java))
                    }
                    "request" -> {
                        if (call.arguments == "contacts") {
                            activity.requestPermissions(arrayOf(Manifest.permission.READ_CONTACTS), 7402)
                        } else if (call.arguments == "notifications") {
                            activity.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                        } else if (call.arguments == "accessibility") {
                            activity.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                        } else if (call.arguments == "overlay" && !Settings.canDrawOverlays(activity)) {
                            activity.startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                                Uri.fromParts("package", activity.packageName, null)))
                        }
                    }
                    "state" -> NodeService.active?.refreshOverlay()
                    else -> {
                        result.notImplemented()
                        return@setMethodCallHandler
                    }
                }
                result.success(NodeService.snapshot(activity))
            } catch (_: Exception) {
                result.error("unavailable", "Device node action unavailable", null)
            }
        }
        events.setStreamHandler(this)
    }

    override fun onListen(arguments: Any?, events: EventChannel.EventSink) {
        sink = events
        NodeService.listeners.add(changed)
        changed()
    }

    override fun onCancel(arguments: Any?) {
        NodeService.listeners.remove(changed)
        sink = null
    }

    fun close() {
        onCancel(null)
        clipboard.close()
        methods.setMethodCallHandler(null)
        events.setStreamHandler(null)
    }
}
