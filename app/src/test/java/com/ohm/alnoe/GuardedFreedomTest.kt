package com.ohm.alnoe

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

/** "Free, except what you'd regret" on the phone: folded auto rows, the asks-because line, and what buzzes. */
class GuardedFreedomTest {
    private fun card(readable: String, auto: Boolean = false, resolution: String? = null, asks: List<String> = emptyList()) =
        ApprovalCardData(
            headline = "Codex wants to run: $readable", whyStopped = "Codex wants to run a command",
            exactAction = readable, readableAction = readable, target = "this PC", recentActions = emptyList(),
            risk = "low", resolution = resolution, auto = auto, asksBecause = asks
        )

    private fun msg(id: String, agent: String = "codex", kind: String = "approval_card", text: String = "",
                    card: ApprovalCardData? = null) =
        WorkspaceMessage(id = id, agent = agent, colour = "#fff", kind = kind, text = text, card = card)

    private val agents = mapOf(
        "codex" to AgentSpec("codex", "Codex", "#fff", "#000", "CDX", "", AgentRunState.IDLE),
        "claude" to AgentSpec("claude", "Claude", "#fff", "#000", "CLD", "", AgentRunState.IDLE)
    )

    @Test
    fun parsesAutoAndAsksBecauseFromTheStream() {
        val json = JSONObject(
            """{"seq":3,"agents":{},"messages":[
              {"id":"m1","agent":"codex","colour":"#fff","kind":"approval_card","text":"","auto":true,
               "card_status":"approved","card":{"headline":"h","why_stopped":"w","exact_action":"npm test",
               "readable_action":"npm test","target":"t","recent_actions":[],"risk":"low"}},
              {"id":"m2","agent":"codex","colour":"#fff","kind":"approval_card","text":"",
               "card_status":"pending","card":{"headline":"h","why_stopped":"w","exact_action":"git push",
               "readable_action":"git push","target":"t","recent_actions":[],"risk":"medium",
               "asks_because":["it pushes or publishes outside this PC"]}}]}"""
        )
        val snap = AlnoeClient.parseStreamSnapshot(json)
        assertTrue(snap.messages[0].card!!.auto)
        assertFalse(snap.messages[1].card!!.auto)
        assertEquals(listOf("it pushes or publishes outside this PC"), snap.messages[1].card!!.asksBecause)
    }

    @Test
    fun consecutiveAutoRowsFoldIntoOneAndTheAskStandsAlone() {
        val list = listOf(
            msg("1", card = card("ls", auto = true, resolution = "approved")),
            msg("2", card = card("npm test", auto = true, resolution = "approved")),
            msg("3", card = card("npm run build", auto = true, resolution = "approved")),
            msg("4", card = card("git push", asks = listOf("it pushes or publishes outside this PC"))),
            msg("5", card = card("git status", auto = true, resolution = "approved"))
        )
        val shown = WorkspaceEngine.collapseAutoRuns(list)
        assertEquals(listOf("3", "4", "5"), shown.map { it.id })   // key = the newest row, so scroll-to-last still works
        assertEquals(3, shown[0].autoCount)
        assertEquals(listOf("ls", "npm test", "npm run build"), shown[0].autoActions)
        assertEquals(1, shown[2].autoCount)
    }

    @Test
    fun autoRunsFromDifferentAgentsDoNotMerge() {
        val list = listOf(
            msg("1", agent = "codex", card = card("ls", auto = true, resolution = "approved")),
            msg("2", agent = "claude", card = card("ls", auto = true, resolution = "approved"))
        )
        assertEquals(2, WorkspaceEngine.collapseAutoRuns(list).size)
    }

    @Test
    fun theAskBuzzesWithItsReasonButRoutineRowsNeverDo() {
        val alerts = NotifyRules.alertsFor(
            listOf(
                msg("1", card = card("npm test", auto = true, resolution = "approved")),
                msg("2", card = card("git push", asks = listOf("it pushes or publishes outside this PC")))
            ),
            agents
        )
        assertEquals(1, alerts.size)
        assertEquals("2", alerts[0].messageId)
        assertEquals("Codex needs your yes", alerts[0].title)
        assertTrue(alerts[0].text.contains("pushes or publishes"))
        assertTrue(alerts[0].urgent)
    }

    @Test
    fun questionsAndFinishedJobsBuzzButYourOwnMessagesDoNot() {
        val alerts = NotifyRules.alertsFor(
            listOf(
                msg("1", agent = "claude", kind = "ask", text = "Which branch should I use?"),
                msg("2", agent = "codex", kind = "status", text = "Codex finished"),
                msg("3", agent = "codex", kind = "status", text = "Codex is ready"),
                msg("4", agent = "person", kind = "say", text = "go"),
                msg("5", agent = "codex", card = card("rm -rf x", resolution = "declined"))
            ),
            agents
        )
        assertEquals(listOf("1", "2"), alerts.map { it.messageId })
        assertEquals("Claude has a question", alerts[0].title)
        assertEquals("Codex finished", alerts[1].title)
        assertFalse(alerts[1].urgent)
    }

    @Test
    fun aDecidedOrExpiredCardNeverBuzzes() {
        val alerts = NotifyRules.alertsFor(
            listOf(
                msg("1", card = card("git push", resolution = "approved")),
                msg("2", card = card("git push", resolution = "expired"))
            ),
            agents
        )
        assertTrue(alerts.isEmpty())
    }
}
