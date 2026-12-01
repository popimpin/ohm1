package com.ohm.alnoe

enum class Moment {
    SECOND_PC,
    VISUAL_FILES,
    ALWAYS_ON
}

data class Hint(
    val moment: Moment,
    val title: String,
    val body: String,
    val url: String
)

/** Pure rules and copy for "More with Ohm" hints (R1-R4, K1-K2). No Android or network imports. */
object MoreWithOhm {
    private val VISUAL_EXTENSIONS = setOf(
        ".html",
        ".htm",
        ".css",
        ".svg",
        ".jsx",
        ".tsx",
        ".vue"
    )

    private val HINTS: Map<Moment, Hint> = mapOf(
        Moment.SECOND_PC to Hint(
            moment = Moment.SECOND_PC,
            title = "Run across more than one PC",
            body = "The free app keeps working with the PC you just scanned. Full Ohm links your machines into one shared workspace.",
            url = "https://agent-ohm.com/"
        ),
        Moment.VISUAL_FILES to Hint(
            moment = Moment.VISUAL_FILES,
            title = "Preview visual pages live",
            body = "Ohm Design Space renders pages and styles live as agents edit them, so you can review layouts beside the diff.",
            url = "https://agent-ohm.com/design-space/"
        ),
        Moment.ALWAYS_ON to Hint(
            moment = Moment.ALWAYS_ON,
            title = "Always-on companion",
            body = "Full Ohm keeps your workspace reachable around the clock with multi-device sync and background agent runs.",
            url = "https://agent-ohm.com/app/"
        )
    )

    fun hintFor(moment: Moment, shown: Set<Moment>, dismissed: Set<Moment>): Hint? {
        if (moment in shown || moment in dismissed) return null
        return HINTS.getValue(moment)
    }

    fun isSecondPc(currentServerId: String?, scannedServerId: String): Boolean {
        val current = currentServerId?.trim().orEmpty()
        val scanned = scannedServerId.trim()
        return current.isNotEmpty() && scanned.isNotEmpty() && current != scanned
    }

    fun touchesVisualFiles(paths: List<String>): Boolean {
        return paths.any { raw ->
            val lower = raw.trim().lowercase()
            VISUAL_EXTENSIONS.any { ext -> lower.endsWith(ext) }
        }
    }

    fun menuRows(): List<Hint> = Moment.values().map { HINTS.getValue(it) }
}
