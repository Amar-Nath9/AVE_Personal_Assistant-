package dev.ave.ave_mobile

import android.content.Context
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
    fun nativeDecoderRejectsDuplicateKeys() {
        assertThrows(IllegalArgumentException::class.java) {
            strictObject("""{"v":1,"v":1}""")
        }
    }
}
