package dev.ave.ave_mobile

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.DocumentsContract
import org.json.JSONArray
import org.json.JSONObject
import java.security.MessageDigest

internal object TreeBridge {
    const val REQUEST = 7410
    private fun preferences(context: Context) = context.getSharedPreferences("ave.tree", Context.MODE_PRIVATE)

    @Suppress("DEPRECATION")
    fun select(activity: Activity) {
        activity.startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION), REQUEST)
    }

    fun accept(activity: Activity, result: Int, data: Intent?) {
        val uri = data?.data ?: return
        if (result != Activity.RESULT_OK || !DocumentsContract.isTreeUri(uri)) return
        val prefs = preferences(activity)
        val previous = prefs.getString("uri", null)
        activity.contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
        check(prefs.edit().putString("uri", uri.toString()).commit())
        if (previous != null && previous != uri.toString()) runCatching {
            activity.contentResolver.releasePersistableUriPermission(Uri.parse(previous), Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
    }

    private fun permission(context: Context): Uri? {
        val uri = preferences(context).getString("uri", null)?.let(Uri::parse) ?: return null
        return uri.takeIf { DocumentsContract.isTreeUri(uri) && context.contentResolver.persistedUriPermissions.any {
            grant -> grant.uri == uri && grant.isReadPermission
        } }
    }

    fun available(context: Context) = permission(context) != null
    private data class Child(val id: String, val ref: String, val name: String, val directory: Boolean)

    private fun children(context: Context, tree: Uri, parent: String): List<Child> {
        val uri = DocumentsContract.buildChildDocumentsUriUsingTree(tree, parent)
        val projection = arrayOf("document_id", "_display_name", "mime_type", "flags")
        return requireNotNull(context.contentResolver.query(uri, projection, null, null, null)).use { cursor ->
            buildList {
                var scanned = 0
                while (cursor.moveToNext() && scanned++ < 64 && size < 24) {
                    val id = cursor.getString(0)
                    val name = cursor.getString(1)?.take(120) ?: continue
                    if (id == parent || name.isBlank() || name.any { it.isISOControl() } ||
                        protectedSurface.containsMatchIn(name) ||
                        cursor.getInt(3) and DocumentsContract.Document.FLAG_VIRTUAL_DOCUMENT != 0) continue
                    val mime = cursor.getString(2)
                    if (mime != "text/plain" && mime != DocumentsContract.Document.MIME_TYPE_DIR) continue
                    val ref = MessageDigest.getInstance("SHA-256")
                        .digest("$parent\u0000$id".toByteArray(Charsets.UTF_8))
                        .joinToString("") { "%02x".format(it.toInt() and 255) }
                    add(Child(id, ref, name, mime == DocumentsContract.Document.MIME_TYPE_DIR))
                }
            }
        }
    }

    private fun find(context: Context, tree: Uri, ref: String, directory: Boolean): Child {
        hash(ref)
        val frontier = java.util.ArrayDeque<Pair<String, Int>>().apply {
            add(DocumentsContract.getTreeDocumentId(tree) to 0)
        }
        val seen = mutableSetOf<String>()
        while (frontier.isNotEmpty() && seen.size < 24) {
            val (parent, depth) = frontier.removeFirst()
            if (!seen.add(parent)) continue
            for (child in children(context, tree, parent)) {
                if (child.ref == ref && child.directory == directory) return child
                if (child.directory && depth < 2) frontier.add(child.id to depth + 1)
            }
        }
        error("Document outside allowed tree")
    }

    fun file(context: Context, ref: String): Uri {
        val tree = requireNotNull(permission(context))
        return DocumentsContract.buildDocumentUriUsingTree(tree, find(context, tree, ref, false).id)
    }

    fun list(context: Context, ref: String): JSONObject {
        val tree = requireNotNull(permission(context))
        val parent = if (ref == "root") DocumentsContract.getTreeDocumentId(tree) else find(context, tree, ref, true).id
        val result = JSONArray()
        children(context, tree, parent).forEach {
            result.put(JSONObject().put("ref", it.ref).put("name", it.name)
                .put("kind", if (it.directory) "directory" else "text"))
        }
        return JSONObject().put("tool", "file.list").put("entries", result)
    }
}
