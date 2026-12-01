package com.ohm.alnoe

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Sprint 32: keeps watching the PC while the phone is in your pocket, so an agent never sits stuck waiting on you.
 *
 * The cockpit's own long poll lives in the screen and stops when Android parks the app; this foreground service keeps
 * one going and buzzes for what [NotifyRules] says matters (a card waiting for you, a question, a finished job).
 * Nothing buzzes while you are looking at Ohm1 - the screen already shows it. It talks only to your paired PC, with
 * the same signed requests as the app.
 */
class WatchService : Service() {
    companion object {
        const val CHANNEL_WATCH = "ohm1_watch"
        const val CHANNEL_ASKS = "ohm1_asks"
        const val CHANNEL_DONE = "ohm1_done"
        const val ACTION_STOP = "com.ohm.alnoe.STOP_WATCH"
        private const val ID_WATCH = 3201

        /** Set by the activity: true while the cockpit is on screen. */
        @Volatile var appVisible: Boolean = false

        fun start(context: Context) {
            ContextCompat.startForegroundService(context, Intent(context, WatchService::class.java))
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, WatchService::class.java))
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var loop: Job? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val nm = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL_WATCH, "Watching your agents", NotificationManager.IMPORTANCE_MIN)
                    .apply { description = "Shown while Ohm1 keeps an eye on your PC's agents." }
            )
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL_ASKS, "An agent needs you", NotificationManager.IMPORTANCE_HIGH)
                    .apply { description = "A card waiting for your yes, or an agent's question."; enableVibration(true) }
            )
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL_DONE, "An agent finished", NotificationManager.IMPORTANCE_DEFAULT)
                    .apply { description = "An agent finished the job you gave it." }
            )
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        val ongoing = watchNotification()
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(ID_WATCH, ongoing, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(ID_WATCH, ongoing)
        }
        if (loop?.isActive != true) loop = scope.launch { watch() }
        return START_STICKY
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private suspend fun watch() {
        var sinceSeq = 0
        var seen: MutableSet<String>? = null   // null until the first answer: what is already there never buzzes
        while (scope.isActive) {
            val session = DeviceKeyStore.load(this)
            if (session == null) {
                stopSelf()
                return
            }
            val result = AlnoeClient.fetchStream(session, sinceSeq, waitSeconds = 25)
            val snap = result.getOrNull()
            if (snap == null) {
                if (result.exceptionOrNull() is UnauthorizedException) {
                    stopSelf()   // this phone was removed on the PC: stop watching rather than retry forever
                    return
                }
                delay(5_000L)
                continue
            }
            val known = seen
            if (known == null) {
                seen = snap.messages.map { it.id }.toMutableSet()
            } else {
                val fresh = snap.messages.filter { it.id !in known }
                known.addAll(fresh.map { it.id })
                if (!appVisible) NotifyRules.alertsFor(fresh, snap.agents).forEach(::post)
            }
            sinceSeq = snap.seq
        }
    }

    private fun openAppIntent(): PendingIntent = PendingIntent.getActivity(
        this, 0,
        Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
    )

    private fun watchNotification(): Notification {
        val stop = PendingIntent.getService(
            this, 1, Intent(this, WatchService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        return builder(CHANNEL_WATCH)
            .setContentTitle("Ohm1 is watching your agents")
            .setContentText("You'll get a buzz when one needs you.")
            .setOngoing(true)
            .setContentIntent(openAppIntent())
            .addAction(Notification.Action.Builder(null, "Stop watching", stop).build())
            .build()
    }

    private fun post(alert: PhoneAlert) {
        val nm = getSystemService(NotificationManager::class.java)
        val n = builder(if (alert.urgent) CHANNEL_ASKS else CHANNEL_DONE)
            .setContentTitle(alert.title)
            .setContentText(alert.text)
            .setStyle(Notification.BigTextStyle().bigText(alert.text))
            .setAutoCancel(true)
            .setContentIntent(openAppIntent())
            .build()
        nm.notify(alert.messageId.hashCode(), n)
    }

    @Suppress("DEPRECATION")
    private fun builder(channel: String): Notification.Builder =
        (if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) Notification.Builder(this, channel)
        else Notification.Builder(this)).setSmallIcon(android.R.drawable.stat_notify_chat)
}
