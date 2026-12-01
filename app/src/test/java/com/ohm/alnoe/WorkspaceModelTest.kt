package com.ohm.alnoe

import org.junit.Assert.*
import org.junit.Test
import java.io.File

class WorkspaceModelTest {
    private fun loadAgentsFixture(): Map<String, AgentSpec> {
        val raw = File("src/main/assets/agents.json").readText(Charsets.UTF_8)
        return WorkspaceEngine.parseAgentsJson(raw)
    }

    @Test
    fun agentsJsonLoadsAllFourAgentsWithDaylightColours() {
        val agents = loadAgentsFixture()
        assertEquals(4, agents.size)
        assertTrue(agents.containsKey("claude"))
        assertTrue(agents.containsKey("agy"))
        assertTrue(agents.containsKey("codex"))
        assertTrue(agents.containsKey("ollama"))
        agents.values.forEach {
            assertTrue(it.darkColour.startsWith("#"))
            assertTrue(it.daylightColour.startsWith("#"))
            assertTrue(it.badge.isNotBlank())
        }
    }

    @Test
    fun bareSendWithoutTargetAgentIsRefused() {
        val agents = loadAgentsFixture()
        val state = WorkspaceEngine.initialCockpitState(agents).copy(targetAgent = null)
        val after = WorkspaceEngine.trySendReply(state, "go ahead", shownTarget = null)
        assertEquals(state.messages.size, after.messages.size)
        assertTrue(after.refusalHint.contains("refused", ignoreCase = true))
    }

    @Test
    fun oneAskPrelocksAndTwoAsksAutoAdvance() {
        val agents = loadAgentsFixture()
        val state1 = WorkspaceEngine.initialCockpitState(agents)
        assertEquals("agy", state1.targetAgent)

        val secondAsk = WorkspaceMessage(
            id = "msg_000005",
            agent = "codex",
            colour = agents.getValue("codex").darkColour,
            kind = "ask",
            text = "Run lint?",
            ts = 1005L
        )
        val state2 = state1.copy(messages = state1.messages + secondAsk)
        assertEquals("agy", WorkspaceEngine.suggestTarget(state2))

        val afterFirst = WorkspaceEngine.trySendReply(state2, "sprint-9", shownTarget = "agy")
        assertEquals("codex", afterFirst.targetAgent)

        val afterSecond = WorkspaceEngine.trySendReply(afterFirst, "yes", shownTarget = "codex")
        assertNull(afterSecond.targetAgent)
    }

    @Test
    fun leadingNamePrefixOverridesAndUnknownNameRefused() {
        val agents = loadAgentsFixture()
        val state = WorkspaceEngine.initialCockpitState(agents)
        assertEquals("codex", WorkspaceEngine.suggestTarget(state, "Codex, check status"))

        val refused = WorkspaceEngine.trySendReply(state, "UnknownBot, hello", shownTarget = "agy")
        assertEquals(state.messages.size, refused.messages.size)
        assertTrue(refused.refusalHint.contains("Refused", ignoreCase = true))
    }

    @Test
    fun targetChangedBetweenShowAndSendIsRefused() {
        val agents = loadAgentsFixture()
        val state = WorkspaceEngine.initialCockpitState(agents)
        val refused = WorkspaceEngine.trySendReply(state, "Codex, run tests", shownTarget = "agy")
        assertEquals(state.messages.size, refused.messages.size)
        assertTrue(refused.refusalHint.contains("changed", ignoreCase = true))
    }

    @Test
    fun approvingCardResolvesAndAppendsStatusMessage() {
        val agents = loadAgentsFixture()
        val state = WorkspaceEngine.initialCockpitState(agents)
        val after = WorkspaceEngine.resolveApprovalCard(state, "msg_000003", approved = true)
        assertEquals(state.messages.size + 1, after.messages.size)
        val cardMsg = after.messages.first { it.id == "msg_000003" }
        assertEquals("approved", cardMsg.card?.resolution)
        assertEquals("status", after.messages.last().kind)
    }

    @Test
    fun oneTapCorrectionLogsChangeAndUpdatesTarget() {
        val agents = loadAgentsFixture()
        val state = WorkspaceEngine.initialCockpitState(agents)
        val corrected = WorkspaceEngine.recordCorrection(state, "fix the bug", "codex")
        assertEquals("codex", corrected.targetAgent)
        assertEquals("corrected", corrected.targetKind)
        assertEquals(1, corrected.corrections.size)
        assertEquals("agy", corrected.corrections.first().routed)
        assertEquals("codex", corrected.corrections.first().chosen)
    }

    @Test
    fun streamSnapshotParsesAgentsAskAndApprovalCard() {
        val raw = """
            {
              "ok": true,
              "seq": 4,
              "agents": {
                "agy": {"label": "Agy", "colour": "#A371F7", "daylight_colour": "#6D28D9", "badge": "AGY"},
                "codex": {"label": "Codex", "colour": "#3FB950", "daylight_colour": "#15803D", "badge": "CDX"}
              },
              "waiting_queue": [{"agent": "agy", "message_id": "msg_000001"}],
              "messages": [
                {"id": "msg_000001", "agent": "agy", "colour": "#A371F7", "kind": "ask", "text": "Which branch?", "ts": 1001},
                {
                  "id": "msg_000002",
                  "agent": "codex",
                  "colour": "#3FB950",
                  "kind": "approval_card",
                  "text": "Codex wants to push",
                  "ts": 1002,
                  "card": {
                    "headline": "Codex wants to push",
                    "why_stopped": "Remote write",
                    "exact_action": "git push origin sprint-13",
                    "target": "origin/sprint-13",
                    "recent_actions": [],
                    "risk": "medium",
                    "resolution": null
                  }
                }
              ],
              "suggested": {"agent": "agy", "kind": "reply"}
            }
        """.trimIndent()
        val snap = AlnoeClient.parseStreamSnapshot(org.json.JSONObject(raw))
        assertEquals(4, snap.seq)
        assertEquals(2, snap.messages.size)
        assertEquals(AgentRunState.ASKING, snap.agents.getValue("agy").state)
        assertEquals("agy", snap.suggested.agent)
        assertEquals("git push origin sprint-13", snap.messages[1].card?.exactAction)
    }

    @Test
    fun undecidedPromptReturnsNullTargetInsteadOfLead() {
        val agents = loadAgentsFixture()
        val state = WorkspaceEngine.initialCockpitState(agents).copy(
            messages = emptyList(),
            targetAgent = null
        )
        val sug = WorkspaceEngine.suggestRoute(state, "hello there")
        assertNull(sug.agent)
        assertNull(sug.kind)
    }

    @Test
    fun agentToAgentMessageHeaderShowsRouteArrows() {
        val agents = loadAgentsFixture()
        val targeted = WorkspaceMessage(
            id = "msg_000010",
            agent = "claude",
            colour = agents.getValue("claude").darkColour,
            kind = "say",
            text = "check the build",
            targetAgent = "agy",
            ts = 1010L
        )
        val untargeted = targeted.copy(id = "msg_000011", targetAgent = null)
        val fromPerson = WorkspaceMessage(
            id = "msg_000012",
            agent = "person",
            colour = WorkspaceEngine.PERSON_DARK,
            kind = "say",
            text = "@agy hello",
            targetAgent = "agy",
            ts = 1012L
        )
        assertEquals("CLAUDE \u2192 AGY", WorkspaceEngine.messageHeaderLabel(targeted, agents))
        assertEquals("Claude", WorkspaceEngine.messageHeaderLabel(untargeted, agents))
        assertEquals("You", WorkspaceEngine.messageHeaderLabel(fromPerson, agents))
    }

    @Test
    fun diffJsonParsesCountsTruncatedAndBinary() {
        val raw = """
            {
              "ok": true,
              "seq": 9,
              "agents": {
                "codex": {"label": "Codex", "colour": "#3FB950", "daylight_colour": "#15803D", "badge": "CDX"}
              },
              "waiting_queue": [],
              "messages": [
                {
                  "id": "msg_000009",
                  "agent": "codex",
                  "colour": "#3FB950",
                  "kind": "result",
                  "text": "Updated files",
                  "ts": 1009,
                  "diff": {
                    "added": 12,
                    "removed": 3,
                    "truncated": true,
                    "files": [
                      {
                        "path": "a.txt",
                        "status": "modified",
                        "added": 2,
                        "removed": 1,
                        "binary": false,
                        "hunks": [
                          {
                            "header": "@@ -1,3 +1,4 @@",
                            "lines": [" one", "-two", "+TWO", "+four"]
                          }
                        ]
                      },
                      {
                        "path": "img.bin",
                        "status": "added",
                        "added": 0,
                        "removed": 0,
                        "binary": true,
                        "hunks": []
                      }
                    ]
                  }
                }
              ],
              "suggested": {"agent": null, "kind": null}
            }
        """.trimIndent()
        val snap = AlnoeClient.parseStreamSnapshot(org.json.JSONObject(raw))
        val msg = snap.messages.single()
        val diff = msg.diff
        assertNotNull(diff)
        assertEquals(12, diff!!.added)
        assertEquals(3, diff.removed)
        assertTrue(diff.truncated)
        assertEquals(2, diff.files.size)
        assertFalse(diff.files[0].binary)
        assertEquals("@@ -1,3 +1,4 @@", diff.files[0].hunks.single().header)
        assertTrue(diff.files[1].binary)
        assertTrue(diff.files[1].hunks.isEmpty())
        assertEquals("2 files changed  +12  \u22123", WorkspaceEngine.diffChipText(msg))
    }

    @Test
    fun hunkQuoteFormatsHeaderAndUpToThreeChangedLines() {
        val hunk = DiffHunkData(
            header = "@@ -1,5 +1,6 @@",
            lines = listOf(" ctx", "-old1", "+new1", "+new2", "+new3", "+new4")
        )
        val expected = "About src/app.py @@ -1,5 +1,6 @@:\n> -old1\n> +new1\n> +new2\n\n"
        assertEquals(expected, WorkspaceEngine.formatHunkQuote("src/app.py", hunk))
    }

    @Test
    fun messageWithoutDiffShowsNoChip() {
        val msg = WorkspaceMessage(
            id = "msg_000020",
            agent = "codex",
            colour = "#3FB950",
            kind = "say",
            text = "All green",
            ts = 1020L
        )
        assertNull(msg.diff)
        assertNull(WorkspaceEngine.diffChipText(msg))
    }

    @Test
    fun sessionsJsonParsesRowsStatesMinutesAndThreeUsageWordings() {
        val raw = """
            {
              "ok": true,
              "sessions": [
                {
                  "agent": "claude",
                  "name": "Lead reviewer",
                  "state": "idle",
                  "last_ts": 1000.0,
                  "usage": {
                    "model": "claude-opus",
                    "context_tokens": 84000,
                    "context_window": null,
                    "percent": null,
                    "turn_tokens": 1200,
                    "ts": 1000.0
                  }
                },
                {
                  "agent": "codex",
                  "name": "Codex",
                  "state": "working",
                  "last_ts": 1120.0,
                  "usage": {
                    "model": "codex",
                    "context_tokens": 62000,
                    "context_window": 200000,
                    "percent": 31,
                    "turn_tokens": 500,
                    "ts": 1120.0
                  }
                },
                {
                  "agent": "agy",
                  "name": "Agy",
                  "state": "offline",
                  "last_ts": null,
                  "usage": null
                }
              ]
            }
        """.trimIndent()
        val rows = WorkspaceEngine.parseSessionsJson(org.json.JSONObject(raw))
        assertEquals(3, rows.size)

        val claude = rows[0]
        assertEquals("Lead reviewer", claude.name)
        assertEquals("idle", WorkspaceEngine.sessionStateWord(claude.state))
        assertEquals("last active 5 min ago", WorkspaceEngine.formatLastActive(claude.lastTs, nowSec = 1300L))
        assertEquals("Claude Opus \u00b7 84k tokens in context", WorkspaceEngine.formatUsageLine(claude.usage))

        val codex = rows[1]
        assertEquals("working", WorkspaceEngine.sessionStateWord(codex.state))
        assertEquals("last active 3 min ago", WorkspaceEngine.formatLastActive(codex.lastTs, nowSec = 1300L))
        assertEquals("Codex \u00b7 31% of context", WorkspaceEngine.formatUsageLine(codex.usage))

        val agy = rows[2]
        assertEquals("offline", WorkspaceEngine.sessionStateWord(agy.state))
        assertEquals("never active", WorkspaceEngine.formatLastActive(agy.lastTs, nowSec = 1300L))
        assertEquals("usage not reported", WorkspaceEngine.formatUsageLine(agy.usage))
    }

    @Test
    fun sessionFilterKeepsOnlyAgentMessagesAndRepliesToIt() {
        val msgs = listOf(
            WorkspaceMessage("m1", "claude", "#6CB6FF", "say", "hi", ts = 1L),
            WorkspaceMessage("m2", "person", "#E6EDF3", "say", "to claude", targetAgent = "claude", ts = 2L),
            WorkspaceMessage("m3", "codex", "#3FB950", "say", "edited", ts = 3L),
            WorkspaceMessage("m4", "person", "#E6EDF3", "say", "to codex", targetAgent = "codex", ts = 4L)
        )
        val filtered = WorkspaceEngine.filterMessagesForAgent(msgs, "claude")
        assertEquals(listOf("m1", "m2"), filtered.map { it.id })
        assertEquals(listOf("m1", "m2", "m3", "m4"), WorkspaceEngine.filterMessagesForAgent(msgs, null).map { it.id })
    }

    @Test
    fun sessionRenameValidationMirrorsServerRules() {
        assertEquals("Lead reviewer", WorkspaceEngine.validateSessionName("  Lead reviewer  "))
        assertEquals("x".repeat(40), WorkspaceEngine.validateSessionName("x".repeat(40)))
        assertNull(WorkspaceEngine.validateSessionName(""))
        assertNull(WorkspaceEngine.validateSessionName("   "))
        assertNull(WorkspaceEngine.validateSessionName("x".repeat(41)))
        assertNull(WorkspaceEngine.validateSessionName("two\nlines"))
        assertNull(WorkspaceEngine.validateSessionName("two\rlines"))
    }

    @Test
    fun gitStatusParsesCountsMoreFilesDetachedAndBusyLine() {
        val raw = """
            {
              "ok": true,
              "branch": null,
              "upstream": null,
              "ahead": 2,
              "behind": 1,
              "files": [
                {"path": "a.txt", "status": "modified"},
                {"path": "b.txt", "status": "untracked"}
              ],
              "more_files": 5,
              "clean": false,
              "token": "tok123",
              "busy_agents": ["codex"]
            }
        """.trimIndent()
        val st = WorkspaceEngine.parseGitStatusJson(org.json.JSONObject(raw))
        assertNull(st.branch)
        assertEquals("not on a branch", WorkspaceEngine.gitBranchSummary(st))
        assertEquals(7, WorkspaceEngine.gitTotalFileCount(st))
        assertEquals(5, st.moreFiles)
        assertEquals("M", WorkspaceEngine.gitStatusLetter("modified"))
        assertEquals("?", WorkspaceEngine.gitStatusLetter("untracked"))
        assertEquals("codex is still working - its changes may be half done.", WorkspaceEngine.gitBusyLine(st.busyAgents))
        assertFalse(WorkspaceEngine.canSubmitGitCommit(st, "   "))
        assertTrue(WorkspaceEngine.canSubmitGitCommit(st, "Ship it"))
    }

    @Test
    fun gitPushPreviewAnd409OutcomesPreserveFreshState() {
        val previewJson = """
            {
              "ok": true,
              "branch": "main",
              "remote": "origin",
              "upstream": "origin/main",
              "command_text": "git push origin main",
              "commits": [{"short": "abc1234", "subject": "Add git sheet"}],
              "more_commits": 1,
              "token": "ptok"
            }
        """.trimIndent()
        val preview = WorkspaceEngine.parseGitPushPreviewJson(org.json.JSONObject(previewJson))
        assertEquals("git push origin main", preview.commandText)
        assertEquals(1, preview.commits.size)
        assertEquals(1, preview.moreCommits)

        val freshStatus = WorkspaceEngine.parseGitStatusJson(
            org.json.JSONObject("""{"branch":"main","upstream":"origin/main","ahead":1,"behind":0,"files":[{"path":"x.kt","status":"added"}],"more_files":0,"clean":false,"token":"newtok"}""")
        )
        val commit409 = GitCommitOutcome.Changed(freshStatus, "Files changed since you looked - here is the new list.")
        assertEquals("newtok", commit409.status.token)

        val push409 = GitPushOutcome.Changed(preview, "Something changed since the preview - check it again.")
        assertEquals("ptok", push409.preview.token)
    }

    @Test
    fun gitErrorLinesCoverEveryContractCode() {
        val codes = listOf(
            "no_project", "git_missing", "not_a_repo", "detached",
            "nothing_to_commit", "empty_message", "changed",
            "nothing_to_push", "no_remote", "git_failed"
        )
        for (code in codes) {
            val line = WorkspaceEngine.gitErrorLine(code, if (code == "git_failed") "hook failed" else "")
            assertTrue("Expected non-empty line for $code", line.isNotBlank())
        }
        assertEquals("hook failed", WorkspaceEngine.gitErrorLine("git_failed", "hook failed"))
    }

    @Test
    fun gitCommitLabelsUseSingularForOneFile() {
        assertEquals("1 file to commit", WorkspaceEngine.gitFilesToCommitLine(1))
        assertEquals("2 files to commit", WorkspaceEngine.gitFilesToCommitLine(2))
        assertEquals("Commit 1 file", WorkspaceEngine.gitCommitButtonLabel(1, busy = false))
        assertEquals("Commit 2 files", WorkspaceEngine.gitCommitButtonLabel(2, busy = false))
        assertEquals("Committing...", WorkspaceEngine.gitCommitButtonLabel(1, busy = true))
    }
}
