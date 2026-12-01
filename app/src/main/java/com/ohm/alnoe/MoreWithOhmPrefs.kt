package com.ohm.alnoe

import android.content.Context

/** Local SharedPreferences storage for MoreWithOhm shown/dismissed state (K4). */
object MoreWithOhmPrefs {
    private const val PREFS = "ohm1_more_with_ohm"
    private const val KEY_SHOWN = "more_with_ohm_shown"
    private const val KEY_DISMISSED = "more_with_ohm_dismissed"
    private const val KEY_LAST_SERVER_ID = "more_with_ohm_last_server_id"

    private fun readSet(context: Context, key: String): Set<Moment> {
        val raw = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getStringSet(key, emptySet())
            ?: emptySet()
        return raw.mapNotNull { name -> runCatching { Moment.valueOf(name) }.getOrNull() }.toSet()
    }

    private fun addToSet(context: Context, key: String, moment: Moment): Set<Moment> {
        val updated = readSet(context, key) + moment
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putStringSet(key, updated.map { it.name }.toSet())
            .apply()
        return updated
    }

    fun shown(context: Context): Set<Moment> = readSet(context, KEY_SHOWN)

    fun dismissed(context: Context): Set<Moment> = readSet(context, KEY_DISMISSED)

    fun markShown(context: Context, moment: Moment): Set<Moment> = addToSet(context, KEY_SHOWN, moment)

    fun markDismissed(context: Context, moment: Moment): Set<Moment> = addToSet(context, KEY_DISMISSED, moment)

    fun lastServerId(context: Context): String? =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getString(KEY_LAST_SERVER_ID, null)
            ?.takeIf { it.isNotBlank() }

    fun rememberServerId(context: Context, serverId: String) {
        if (serverId.isBlank()) return
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString(KEY_LAST_SERVER_ID, serverId)
            .apply()
    }
}
