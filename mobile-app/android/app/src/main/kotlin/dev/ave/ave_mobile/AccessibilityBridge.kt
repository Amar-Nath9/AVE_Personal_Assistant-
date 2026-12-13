package dev.ave.ave_mobile

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.app.KeyguardManager
import android.content.Context
import android.os.Bundle
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONArray
import org.json.JSONObject

class AccessibilityBridge : AccessibilityService() {
    override fun onServiceConnected() {
        connected = this
        refresh()
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) = Unit
    override fun onInterrupt() = Unit
    override fun onDestroy() {
        if (connected === this) connected = null
        super.onDestroy()
    }

    private fun refresh() {
        serviceInfo = serviceInfo.apply {
            packageNames = arrayOf(AndroidScope.configured(this@AccessibilityBridge, "accessibility") ?: "dev.ave.unconfigured")
            flags = flags or AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS
        }
    }

    private fun control(expected: String, resource: String): AccessibilityNodeInfo {
        require(!getSystemService(KeyguardManager::class.java).isDeviceLocked &&
            AndroidScope.configured(this, "accessibility") == expected &&
            !protectedSurface.containsMatchIn(expected) && resource.matches(Regex("[a-zA-Z0-9_]+")))
        val root = requireNotNull(rootInActiveWindow)
        require(root.packageName?.toString() == expected && root.isVisibleToUser && !root.isPassword)
        return root.findAccessibilityNodeInfosByViewId("$expected:id/$resource").single().also {
            require(it.packageName?.toString() == expected && it.isVisibleToUser && it.isEnabled && !it.isPassword)
            require(!protectedSurface.containsMatchIn(it.contentDescription?.toString().orEmpty() + " " +
                (if (it.isEditable) "" else it.text?.toString().orEmpty())))
        }
    }

    companion object {
        private var connected: AccessibilityBridge? = null
        internal fun refreshScope() { connected?.refresh() }
        internal fun available(context: Context) =
            connected != null && AndroidScope.configured(context, "accessibility") != null

        internal fun inspect(expected: String, resource: String, alias: String): JSONObject {
            val node = requireNotNull(connected).control(expected, resource)
            val role = when (node.className?.toString()) {
                "android.widget.Button" -> "button"
                "android.widget.EditText" -> "edit"
                "android.widget.TextView" -> "text"
                else -> error("Unsupported control role")
            }
            return JSONObject().put("tool", "accessibility.inspect")
                .put("controls", JSONArray().put(JSONObject().put("ref", alias).put("role", role)))
        }

        internal fun act(expected: String, resource: String, operation: String, value: String?): Boolean {
            val node = requireNotNull(connected).control(expected, resource)
            return when (operation) {
                "click" -> {
                    require(value == null && node.className?.toString() == "android.widget.Button" && node.isClickable)
                    require(!Regex("send|submit|buy|purchase|transfer|allow|grant", RegexOption.IGNORE_CASE)
                        .containsMatchIn(resource + " " + node.text?.toString().orEmpty()))
                    node.performAction(AccessibilityNodeInfo.ACTION_CLICK)
                }
                "set_text" -> {
                    require(node.className?.toString() == "android.widget.EditText" && node.isEditable &&
                        value != null && value.isNotBlank() && value.length <= 160 &&
                        !protectedSurface.containsMatchIn(value))
                    node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, Bundle().apply {
                        putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, value)
                    })
                }
                else -> false
            }
        }
    }
}
