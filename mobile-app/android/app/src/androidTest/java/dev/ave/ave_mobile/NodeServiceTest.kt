package dev.ave.ave_mobile

import android.app.Activity
import android.app.NotificationManager
import android.content.ComponentName
import android.content.Context
import android.provider.Settings
import androidx.test.core.app.ActivityScenario
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.StandardMethodCodec
import java.nio.ByteBuffer
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class NodeServiceTest {
    @Test
    fun nativeExecutorStartsStoppedAndKeepsSdkBounds() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        if (android.os.Build.VERSION.SDK_INT >= 24) {
            assertEquals(23, context.applicationInfo.minSdkVersion)
        }
        assertEquals(36, context.applicationInfo.targetSdkVersion)
        assertEquals("stopped", NodeService.snapshot(context)["state"])
        assertFalse(NodeService.snapshot(context).containsKey("token"))
    }

    @Test
    fun protectedAppScopesCannotBeConfigured() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        for (kind in listOf("notifications", "accessibility")) {
            assertThrows(IllegalArgumentException::class.java) {
                AndroidScope.save(context, kind, "example.bank.app")
            }
        }
        assertThrows(IllegalArgumentException::class.java) {
            hash("../Downloads")
        }
    }

    @Test
    fun draftReceiptSurvivesLedgerReopen() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val device = java.util.UUID.randomUUID().toString()
        val digest = "a".repeat(64)
        try {
            NodeLedger(context, device).use { ledger ->
                assertEquals("absent", ledger.lookup("fixture", digest))
                org.junit.Assert.assertTrue(ledger.start("fixture", digest))
                ledger.finish("fixture", digest)
            }
            NodeLedger(context, device).use { ledger ->
                assertEquals("applied", ledger.lookup("fixture", digest))
                assertEquals("handed_off", ledger.outcome("fixture", digest))
                assertFalse(ledger.start("fixture", digest))
            }
        } finally {
            context.deleteDatabase("ave-operator-$device.db")
        }
    }

    private class ChannelProbe : BinaryMessenger {
        private val handlers = mutableMapOf<String, BinaryMessenger.BinaryMessageHandler>()
        val events = mutableListOf<Any?>()

        override fun send(channel: String, message: ByteBuffer?) {
            if (message != null) { message.flip(); events.add(StandardMethodCodec.INSTANCE.decodeEnvelope(message)) }
        }

        override fun send(channel: String, message: ByteBuffer?, callback: BinaryMessenger.BinaryReply?) =
            send(channel, message)

        override fun setMessageHandler(channel: String, handler: BinaryMessenger.BinaryMessageHandler?) {
            if (handler == null) handlers.remove(channel) else handlers[channel] = handler
        }

        fun call(channel: String, method: String): Any? {
            var output: Any? = null
            val codec = StandardMethodCodec.INSTANCE
            val message = codec.encodeMethodCall(MethodCall(method, null))
            message.flip()
            handlers.getValue(channel).onMessage(message) { reply ->
                if (reply != null) { reply.flip(); output = codec.decodeEnvelope(reply) }
            }
            return output
        }
    }

    @Test
    fun channelsReportTheSameStoppedStateWithoutStartingNode() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            scenario.onActivity { activity ->
                val probe = ChannelProbe()
                val bridge = NodeBridge(activity, probe)
                try {
                    val snapshot = probe.call("dev.ave/node/methods.v1", "state") as Map<*, *>
                    probe.call("dev.ave/node/events.v1", "listen")
                    assertEquals("stopped", snapshot["state"])
                    assertEquals(snapshot, probe.events.single())
                    probe.call("dev.ave/node/events.v1", "cancel")
                } finally {
                    bridge.close()
                }
            }
        }
    }

    @Test
    fun reportSpecialPermissionsWithoutChangingThem() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val notifier = context.getSystemService(NotificationManager::class.java)
        val listener = if (android.os.Build.VERSION.SDK_INT >= 27)
            notifier.isNotificationListenerAccessGranted(ComponentName(context, NotificationBridge::class.java))
        else false
        val enabled = Settings.Secure.getString(context.contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES)
        val service = ComponentName(context, AccessibilityBridge::class.java)
        val access = enabled.orEmpty().split(':').any { ComponentName.unflattenFromString(it) == service }
        android.util.Log.i("AVE-HARDWARE", "overlay=${Settings.canDrawOverlays(context)} notification=$listener accessibility=$access")
    }

    @Test
    fun draftBuildsAnAddressedManualComposerWhenAvailable() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val number = "+12025550123"
        val draft = ReviewedDraft("job", "effect", "a".repeat(64), "lease",
            System.currentTimeMillis() + 30_000, "sms", number, "AVE fixture")
        val composer = draft.composer(context)
        org.junit.Assume.assumeNotNull(composer)
        requireNotNull(composer)
        assertEquals(android.content.Intent.ACTION_SENDTO, composer.action)
        assertEquals("smsto", composer.data?.scheme)
        assertEquals(number, composer.data?.schemeSpecificPart)
        assertEquals("AVE fixture", composer.getStringExtra("sms_body"))
        assertEquals(android.provider.Telephony.Sms.getDefaultSmsPackage(context), composer.`package`)
    }

    @Test
    fun nativeDecoderRejectsDuplicateKeys() {
        assertThrows(IllegalArgumentException::class.java) {
            strictObject("""{"v":1,"v":1}""")
        }
    }
}
