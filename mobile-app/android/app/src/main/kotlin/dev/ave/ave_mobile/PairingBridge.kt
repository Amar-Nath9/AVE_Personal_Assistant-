package dev.ave.ave_mobile

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodChannel
import java.util.concurrent.Executors

internal class PairingBridge(private val activity: MainActivity, messenger: BinaryMessenger) {
    private val channel = MethodChannel(messenger, "ave/pairing")
    private val main = Handler(Looper.getMainLooper())
    private val executor = Executors.newSingleThreadExecutor()
    private val network = NetworkWatch(activity) {
        main.removeCallbacks(pathChanged)
        main.postDelayed(pathChanged, 500)
    }
    private val pathChanged = Runnable { channel.invokeMethod("networkChanged", null) }

    init {
        network.start()
        channel.setMethodCallHandler { call, result ->
            when (call.method) {
                "alertsState" -> result.success(ApprovalAlertService.running)
                "openApproval" -> result.success(activity.takeApproval())
                "startAlerts" -> {
                    if (Build.VERSION.SDK_INT >= 33 &&
                        activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                        activity.requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 608)
                        result.error("permission", "Allow notifications and enable alerts again.", null)
                    } else if (!PairingBroker.get(activity, "client").exists()) {
                        result.error("unpaired", "Pair this phone before enabling alerts.", null)
                    } else {
                        val intent = Intent(activity, ApprovalAlertService::class.java)
                        if (Build.VERSION.SDK_INT >= 26) activity.startForegroundService(intent) else activity.startService(intent)
                        result.success(true)
                    }
                }
                "stopAlerts" -> {
                    activity.stopService(Intent(activity, ApprovalAlertService::class.java))
                    result.success(false)
                }
                "credentials", "pair", "clear" -> {
                    val role = call.argument<String>("role") ?: "client"
                    if (call.method == "clear") {
                        if (role == "client") activity.stopService(Intent(activity, ApprovalAlertService::class.java))
                        else NodeService.active?.pause()
                    }
                    executor.execute {
                        try {
                            val broker = PairingBroker.get(activity, role)
                            val value = when (call.method) {
                                "pair" -> broker.pair(requireNotNull(call.argument("bundle")), requireNotNull(call.argument("origin")))
                                "credentials" -> broker.credentials(call.argument<Boolean>("force") == true, call.argument("rejected"))
                                else -> { broker.clear(); null }
                            }
                            main.post { result.success(value) }
                        } catch (error: Exception) {
                            val code = (error as? PairingFailure)?.status?.toString() ?: "unavailable"
                            main.post { result.error(code, "Device pairing or renewal unavailable.", null) }
                        }
                    }
                }
                else -> result.notImplemented()
            }
        }
    }

    fun approvalOpened() { channel.invokeMethod("approvalOpened", null) }

    fun close() {
        channel.setMethodCallHandler(null)
        network.close()
        main.removeCallbacksAndMessages(null)
        executor.shutdown()
    }
}
