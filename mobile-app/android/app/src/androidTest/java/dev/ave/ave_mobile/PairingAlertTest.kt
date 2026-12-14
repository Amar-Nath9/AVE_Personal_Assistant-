package dev.ave.ave_mobile

import androidx.test.ext.junit.runners.AndroidJUnit4
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertArrayEquals
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class PairingAlertTest {
    @Test fun serverExpiryLimitsNotificationLifetime() {
        assertEquals(59000L, ApprovalAlertService.remaining("2026-12-14T01:00:01Z", "2026-12-14T01:01:00Z"))
        assertEquals(0L, ApprovalAlertService.remaining("2026-12-14T01:01:01Z", "2026-12-14T01:01:00Z"))
        assertEquals(60000L, ApprovalAlertService.remaining("2026-12-14T01:00:00.000001Z", "2026-12-14T01:10:00Z"))
    }

    @Test fun proofCanonicalizesObjectFields() {
        val path = "/v1/auth/refresh"
        val origin = "https://hub.example.ts.net"
        val nonce = "00000000-0000-4000-8000-000000000001"
        val id = "00000000-0000-4000-8000-000000000002"
        val first = JSONObject().put("role", "client").put("device_id", id)
        val second = JSONObject().put("device_id", id).put("role", "client")
        assertArrayEquals(PairingBroker.proof(path, origin, 100, nonce, first),
            PairingBroker.proof(path, origin, 100, nonce, second))
    }
}
