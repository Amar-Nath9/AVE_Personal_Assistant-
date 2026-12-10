package dev.ave.ave_mobile

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

internal class NodeLedger(context: Context, device: String) :
    SQLiteOpenHelper(context, "ave-operator-$device.db", null, 1) {
    init { setWriteAheadLoggingEnabled(true) }

    override fun onConfigure(db: SQLiteDatabase) {
        db.execSQL("PRAGMA synchronous=FULL")
    }

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("""CREATE TABLE effects(effect TEXT PRIMARY KEY, digest TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('started','applied')))""")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) =
        error("Unsupported operator ledger version")

    fun lookup(effect: String, digest: String): String =
        readableDatabase.query("effects", arrayOf("digest", "state"), "effect=?", arrayOf(effect),
            null, null, null).use {
            if (!it.moveToFirst()) "absent"
            else if (it.getString(0) == digest && it.getString(1) == "applied") "applied"
            else "unknown"
        }

    fun start(effect: String, digest: String): Boolean =
        writableDatabase.insertWithOnConflict("effects", null, ContentValues().apply {
            put("effect", effect); put("digest", digest); put("state", "started")
        }, SQLiteDatabase.CONFLICT_IGNORE) != -1L

    fun finish(effect: String, digest: String) {
        check(writableDatabase.update("effects", ContentValues().apply { put("state", "applied") },
            "effect=? AND digest=? AND state='started'", arrayOf(effect, digest)) == 1)
    }
}
