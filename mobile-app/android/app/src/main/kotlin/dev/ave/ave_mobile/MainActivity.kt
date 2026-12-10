package dev.ave.ave_mobile

import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine

class MainActivity : FlutterActivity() {
    private var bridge: NodeBridge? = null

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        bridge = NodeBridge(this, flutterEngine.dartExecutor.binaryMessenger)
    }

    override fun onResume() {
        super.onResume()
        NodeService.active?.refreshOverlay()
        if (intent?.action == "ave.review.draft") {
            intent.action = null
            NodeService.active?.openDraft(this)
        }
    }

    @Deprecated("FlutterActivity forwards Android activity results")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: android.content.Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == TreeBridge.REQUEST) {
            runCatching { TreeBridge.accept(this, resultCode, data) }
            NodeService.active?.pause()
        }
        if (requestCode == FileBridge.REQUEST) {
            runCatching { FileBridge.accept(this, resultCode, data) }
            NodeService.active?.pause()
        }
    }

    override fun onNewIntent(intent: android.content.Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
    }

    override fun cleanUpFlutterEngine(flutterEngine: FlutterEngine) {
        bridge?.close()
        bridge = null
        super.cleanUpFlutterEngine(flutterEngine)
    }
}
