package dev.ave.ave_mobile

import android.content.Context
import android.content.Intent
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.view.Gravity
import android.view.MotionEvent
import android.view.WindowManager
import android.widget.TextView
import kotlin.math.abs
import kotlin.math.roundToInt

internal class OverlayDot(private val context: Context, pause: () -> Unit) {
    private val manager = context.getSystemService(WindowManager::class.java)
    private val prefs = context.getSharedPreferences("ave.overlay", Context.MODE_PRIVATE)
    private val size = (48 * context.resources.displayMetrics.density).roundToInt()
    @Suppress("DEPRECATION")
    private val layout = WindowManager.LayoutParams(size, size,
        if (Build.VERSION.SDK_INT >= 26) WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        else WindowManager.LayoutParams.TYPE_PHONE,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE, PixelFormat.TRANSLUCENT)
    private val dot = TextView(context)

    init {
        layout.gravity = Gravity.TOP or Gravity.LEFT
        layout.x = if (prefs.getBoolean("right", true)) maxX() else 0
        layout.y = (maxY() * prefs.getFloat("height", .55f)).roundToInt()
        dot.text = "AVE"
        dot.gravity = Gravity.CENTER
        dot.contentDescription = "Open AVE"
        dot.background = GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setColor(0xff00695c.toInt())
        }
        dot.setTextColor(android.graphics.Color.WHITE)
        dot.setOnClickListener {
            runCatching {
                context.startActivity(Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }
        }
        dot.setOnLongClickListener { pause(); true }
        var downX = 0f
        var downY = 0f
        var startX = 0
        var startY = 0
        var moving = false
        dot.setOnTouchListener { view, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downX = event.rawX; downY = event.rawY
                    startX = layout.x; startY = layout.y; moving = false
                    false
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = event.rawX - downX
                    val dy = event.rawY - downY
                    if (abs(dx) > 8 || abs(dy) > 8) moving = true
                    if (moving) {
                        view.cancelLongPress()
                        layout.x = (startX + dx.roundToInt()).coerceIn(0, maxX())
                        layout.y = (startY + dy.roundToInt()).coerceIn(0, maxY())
                        manager.updateViewLayout(dot, layout)
                    }
                    moving
                }
                MotionEvent.ACTION_UP -> {
                    if (moving) {
                        val right = layout.x >= maxX() / 2
                        layout.x = if (right) maxX() else 0
                        prefs.edit().putBoolean("right", right)
                            .putFloat("height", layout.y.toFloat() / maxOf(1, maxY())).apply()
                        manager.updateViewLayout(dot, layout)
                    }
                    moving
                }
                else -> false
            }
        }
        manager.addView(dot, layout)
    }

    private fun maxX() = maxOf(0, context.resources.displayMetrics.widthPixels - size)
    private fun maxY() = maxOf(0, context.resources.displayMetrics.heightPixels - size)
    fun close() { runCatching { manager.removeViewImmediate(dot) } }
}
