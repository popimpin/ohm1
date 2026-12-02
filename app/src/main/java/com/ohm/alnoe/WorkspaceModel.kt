package com.ohm.alnoe

import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

enum class AgentRunState {
    IDLE,
    WORKING,
    ASKING
}

data class AgentSpec(
    val id: String,
    val label: String,
    val darkColour: String,
    val daylightColour: String,
    val badge: String,
    val icon: String,
    val state: AgentRunState = AgentRunState.IDLE
)

data class ApprovalCardData(
    val headline: String,
    val whyStopped: String,
    val exactAction: String,
    val readableAction: String = exactAction,
    val target: String,
    val recentActions: List<String>,
    val risk: String,
    val resolution: String? = null,
    /** Sprint 32: approved by Ohm1's "Free, except what you'd regret" rule, not by a person. */
    val auto: Boolean = false,
    /** Sprint 32: plain-English reasons this one waits for you ("it pushes or publishes outside this PC"). */
    val asksBecause: List<String> = emptyList()
)

data class FileResultData(
    val path: String,
    val kind: String,
    val added: Int,
    val removed: Int
)

data class WorkspaceResultData(
    val type: String,
    val command: String = "",
    val exitCode: Int? = null,
    val durationMs: Long? = null,
    val tail: List<String> = emptyList(),
    val full: List<String> = emptyList(),
    val files: List<FileResultData> = emptyList()
)

data class PlanStepData(
    val step: String,
    val status: String
)

data class DiffHunkData(
    val header: String,
    val lines: List<String> = emptyList()
)

data class DiffFileData(
    val path: String,
    val status: String,
    val added: Int = 0,
    val removed: Int = 0,
    val binary: Boolean = false,
    val hunks: List<DiffHunkData> = emptyList()
)

data class TurnDiffData(
    val files: List<DiffFileData> = emptyList(),
    val added: Int = 0,
    val removed: Int = 0,
    val truncated: Boolean = false
)

data class SessionUsageData(
    val model: String,
    val contextTokens: Int,
    val contextWindow: Int? = null,
    val percent: Int? = null,
    val turnTokens: Int? = null,
    val ts: Double = 0.0
)

data class AgentSessionData(
    val agent: String,
    val name: String,
    val state: String,
    val lastTs: Double? = null,
    val usage: SessionUsageData? = null
)

data class WorkspaceMessage(
    val id: String,
    val agent: String,
    val colour: String,
    val kind: String,
    val text: String,
    val replyTo: String? = null,
    val targetAgent: String? = null,
    val ts: Long = 0L,
    val card: ApprovalCardData? = null,
    val result: WorkspaceResultData? = null,
    val plan: List<PlanStepData> = emptyList(),
    val diff: TurnDiffData? = null,
    /** Sprint 32: how many routine auto rows this one row stands for, oldest first in [autoActions]. */
    val autoCount: Int = 1,
    val autoActions: List<String> = emptyList()
)

data class RouteCorrection(
    val text: String,
    val routed: String?,
    val chosen: String,
    val ts: Long
)

data class RouteSuggestion(
    val agent: String?,
    val kind: String?
)

data class CockpitUiState(
    val isDaylight: Boolean = false,
    val agents: Map<String, AgentSpec> = emptyMap(),
    val messages: List<WorkspaceMessage> = emptyList(),
    val targetAgent: String? = "agy",
    val targetKind: String? = "reply",
    val filterAgent: String? = null,
    val selectedMsgId: String? = "msg_000002",
    val refusalHint: String = "",
    val voiceActive: Boolean = false,
    val corrections: List<RouteCorrection> = emptyList(),
    val isOnline: Boolean = true,
    val statusText: String = "Live",
    val offlineHint: String = "Waiting for PC workspace server...",
    val serverSeq: Int = -1
)

object WorkspaceEngine {

    /**
     * Sprint 32: a guarded agent's routine steps come in as approved "auto" cards. A long job would bury the one
     * real ask under hundreds of them, so consecutive auto rows from the same agent fold into one row, keyed by the
     * newest so the list still scrolls to the latest message.
     */
    fun collapseAutoRuns(messages: List<WorkspaceMessage>): List<WorkspaceMessage> {
        val out = mutableListOf<WorkspaceMessage>()
        for (m in messages) {
            val isAuto = m.card?.auto == true
            val last = out.lastOrNull()
            if (isAuto && last != null && last.card?.auto == true && last.agent == m.agent) {
                val actions = (last.autoActions.ifEmpty { listOf(last.card.readableAction) } + m.card!!.readableAction)
                out[out.size - 1] = m.copy(autoCount = last.autoCount + 1, autoActions = actions.takeLast(50))
            } else {
                out.add(if (isAuto) m.copy(autoCount = 1, autoActions = listOf(m.card!!.readableAction)) else m)
            }
        }
        return out
    }
    val PERSON_DARK = "#E6EDF3"
    val PERSON_DAYLIGHT = "#0F172A"

    private val AT_RE = Regex("""^@([A-Za-z0-9_-]+)\b""")
    private val COLON_RE = Regex("""^([A-Za-z][A-Za-z0-9_-]*)\s*:\s+""")
    private val COMMA_RE = Regex("""^([A-Za-z][A-Za-z0-9_-]*)\s*,\s+""")
    private val COMMON_OPENERS = setOf(
        "yes", "no", "ok", "okay", "sure", "thanks", "thank", "hey", "hi",
        "hello", "please", "wait", "stop", "go", "do", "sorry", "actually"
    )

    fun parseAgentsJson(jsonText: String): Map<String, AgentSpec> {
        val obj = JSONObject(jsonText)
        val out = linkedMapOf<String, AgentSpec>()
        val keys = obj.keys()
        while (keys.hasNext()) {
            val id = keys.next()
            val item = obj.getJSONObject(id)
            out[id] = AgentSpec(
                id = id,
                label = item.getString("label"),
                darkColour = item.getString("colour"),
                daylightColour = item.getString("daylight_colour"),
                badge = item.getString("badge"),
                icon = item.optString("icon", ""),
                state = when (id) {
                    "agy", "codex" -> AgentRunState.ASKING
                    "ollama" -> AgentRunState.WORKING
                    else -> AgentRunState.IDLE
                }
            )
        }
        return out
    }

    fun initialCockpitState(agents: Map<String, AgentSpec>): CockpitUiState {
        fun col(id: String): String = agents[id]?.darkColour ?: PERSON_DARK
        val sample = listOf(
            WorkspaceMessage(
                id = "msg_000001",
                agent = "claude",
                colour = col("claude"),
                kind = "say",
                text = "Finished running the 14 unit tests; all checks passed.",
                ts = 1001L
            ),
            WorkspaceMessage(
                id = "msg_000002",
                agent = "agy",
                colour = col("agy"),
                kind = "ask",
                text = "Which branch should I push to?",
                ts = 1002L
            ),
            WorkspaceMessage(
                id = "msg_000003",
                agent = "codex",
                colour = col("codex"),
                kind = "approval_card",
                text = "Codex wants to run: git push origin sprint-6",
                ts = 1003L,
                card = ApprovalCardData(
                    headline = "Codex wants to run: git push origin sprint-6",
                    whyStopped = "Remote push requires person approval before updating origin.",
                    exactAction = "git push origin sprint-6",
                    target = "origin/sprint-6",
                    recentActions = listOf("ran unit tests (14/14 ok)", "staged 2 workspace files"),
                    risk = "medium"
                )
            ),
            WorkspaceMessage(
                id = "msg_000004",
                agent = "ollama",
                colour = col("ollama"),
                kind = "status",
                text = "Local draft index ready on standby.",
                ts = 1004L
            )
        )
        val base = CockpitUiState(
            isDaylight = false,
            agents = agents,
            messages = sample,
            targetAgent = null,
            selectedMsgId = "msg_000002"
        )
        return base.copy(targetAgent = suggestTarget(base), targetKind = if (suggestTarget(base) != null) "reply" else null)
    }

    /** Returns oldest-first list of unanswered `ask` messages. */
    fun waitingQueue(state: CockpitUiState): List<WorkspaceMessage> {
        val answeredIds = state.messages
            .filter { it.agent == "person" && !it.replyTo.isNullOrBlank() }
            .mapNotNull { it.replyTo }
            .toSet()

        val latestReplyIdx = mutableMapOf<String, Int>()
        state.messages.forEachIndexed { idx, m ->
            if (m.agent == "person" && !m.targetAgent.isNullOrBlank()) {
                latestReplyIdx[m.targetAgent] = idx
            }
        }

        val pending = mutableListOf<WorkspaceMessage>()
        state.messages.forEachIndexed { idx, m ->
            if (m.kind == "ask" && m.id !in answeredIds && (latestReplyIdx[m.agent] ?: -1) <= idx) {
                pending.add(m)
            }
        }
        return pending
    }

    /** Extract leading agent name; throws IllegalArgumentException on unknown agent prefix. */
    fun extractLeadingAgent(text: String, agents: Map<String, AgentSpec>): String? {
        val clean = text.trim()
        if (clean.isEmpty()) return null
        AT_RE.find(clean)?.let { m ->
            val cand = m.groupValues[1].lowercase()
            if (agents.containsKey(cand)) return cand
            throw IllegalArgumentException("Unknown agent in @mention: '${m.groupValues[1]}'")
        }
        COLON_RE.find(clean)?.let { m ->
            val cand = m.groupValues[1].lowercase()
            if (agents.containsKey(cand)) return cand
            throw IllegalArgumentException("Unknown agent prefix: '${m.groupValues[1]}'")
        }
        COMMA_RE.find(clean)?.let { m ->
            val cand = m.groupValues[1].lowercase()
            if (agents.containsKey(cand)) return cand
            if (cand !in COMMON_OPENERS) {
                throw IllegalArgumentException("Unknown agent prefix: '${m.groupValues[1]}'")
            }
        }
        return null
    }

    fun suggestRoute(state: CockpitUiState, draftText: String = ""): RouteSuggestion {
        val named = extractLeadingAgent(draftText, state.agents)
        if (named != null) return RouteSuggestion(named, "direct")
        val waiting = waitingQueue(state).firstOrNull()?.agent
        if (waiting != null) return RouteSuggestion(waiting, "reply")
        val clean = draftText.trim().lowercase()
        if (clean.isEmpty()) return RouteSuggestion(null, null)
        // Lightweight rule check matching route_words.json kinds -> fallback to lead (claude)
        if (listOf("unit test", "refactor", "patch", "bug", "fix", "pytest").any { it in clean }) {
            return RouteSuggestion("codex", "code edit")
        }
        if (listOf("bulk", "sweep", "batch", "many files", "all files").any { it in clean }) {
            return RouteSuggestion("agy", "bulk build")
        }
        if (listOf("offline", "private", "local", "quick", "summarize").any { it in clean }) {
            return RouteSuggestion("ollama", "local quick")
        }
        return RouteSuggestion(null, null)
    }

    fun recordCorrection(
        state: CockpitUiState,
        draftText: String,
        chosenAgent: String
    ): CockpitUiState {
        if (!state.agents.containsKey(chosenAgent)) return state
        val corr = RouteCorrection(
            text = draftText.trim(),
            routed = state.targetAgent,
            chosen = chosenAgent,
            ts = System.currentTimeMillis() / 1000L
        )
        return state.copy(
            targetAgent = chosenAgent,
            targetKind = "corrected",
            corrections = state.corrections + corr,
            refusalHint = ""
        )
    }

    fun suggestTarget(state: CockpitUiState, draftText: String = ""): String? {
        return suggestRoute(state, draftText).agent
    }

    /** Returns [selected] only if a message with that id exists in [messages], else null. */
    fun liveSelectedMsgId(selected: String?, messages: List<WorkspaceMessage>): String? {
        if (selected == null) return null
        return if (messages.any { it.id == selected }) selected else null
    }

    /**
     * Returns the reply_to message id for [target]: the last pending "ask" from [target],
     * else [selected] if it exists in [messages] and belongs to [target], else null.
     */
    fun replyToFor(target: String, selected: String?, messages: List<WorkspaceMessage>): String? {
        val pendingAsk = messages.lastOrNull { it.agent == target && it.kind == "ask" }?.id
        if (pendingAsk != null) return pendingAsk
        if (selected == null) return null
        return messages.firstOrNull { it.id == selected && it.agent == target }?.id
    }

    fun trySendReply(
        state: CockpitUiState,
        rawText: String,
        shownTarget: String? = state.targetAgent
    ): CockpitUiState {
        val clean = rawText.trim()
        if (clean.isEmpty()) {
            return state.copy(refusalHint = "Enter or speak a reply first.")
        }

        val leading = try {
            extractLeadingAgent(clean, state.agents)
        } catch (e: IllegalArgumentException) {
            return state.copy(refusalHint = "Refused: ${e.message}")
        }

        val explicit = state.targetAgent
        val candidates = listOfNotNull(explicit, leading).toSet()
        if (candidates.isEmpty()) {
            return state.copy(refusalHint = "Select an agent first \u2014 bare replies are refused.")
        }
        if (candidates.size > 1) {
            return state.copy(refusalHint = "Refused: target changed between show and send.")
        }
        val resolved = candidates.first()
        if (!state.agents.containsKey(resolved)) {
            return state.copy(refusalHint = "Refused: unknown target '$resolved'.")
        }
        if (shownTarget != null && shownTarget != resolved) {
            return state.copy(refusalHint = "Refused: target changed between show and send.")
        }

        val targetSpec = state.agents.getValue(resolved)
        val nextId = "msg_%06d".format(state.messages.size + 1)
        val personColour = if (state.isDaylight) PERSON_DAYLIGHT else PERSON_DARK
        val replyMsg = WorkspaceMessage(
            id = nextId,
            agent = "person",
            colour = personColour,
            kind = "say",
            text = "To ${targetSpec.label}: $clean",
            replyTo = state.selectedMsgId,
            targetAgent = resolved,
            ts = 1000L + state.messages.size + 1L
        )
        val updatedAgents = state.agents.toMutableMap()
        if (targetSpec.state == AgentRunState.ASKING) {
            updatedAgents[resolved] = targetSpec.copy(state = AgentRunState.IDLE)
        }
        val nextState = state.copy(
            agents = updatedAgents,
            messages = state.messages + replyMsg,
            refusalHint = "",
            voiceActive = false
        )
        // Auto-advance to the next open ask in the waiting queue
        return nextState.copy(targetAgent = suggestTarget(nextState))
    }

    fun resolveApprovalCard(state: CockpitUiState, messageId: String, approved: Boolean): CockpitUiState {
        val targetMsg = state.messages.firstOrNull { it.id == messageId && it.kind == "approval_card" }
            ?: return state
        val card = targetMsg.card ?: return state
        if (card.resolution != null) return state

        val verdict = if (approved) "approved" else "declined"
        val updatedMessages = state.messages.map { m ->
            if (m.id == messageId) m.copy(card = card.copy(resolution = verdict)) else m
        }
        val agentSpec = state.agents[targetMsg.agent]
        val updatedAgents = state.agents.toMutableMap()
        if (agentSpec != null) {
            updatedAgents[targetMsg.agent] = agentSpec.copy(state = AgentRunState.IDLE)
        }
        val personColour = if (state.isDaylight) PERSON_DAYLIGHT else PERSON_DARK
        val statusMsg = WorkspaceMessage(
            id = "msg_%06d".format(updatedMessages.size + 1),
            agent = "person",
            colour = personColour,
            kind = "status",
            text = "${if (approved) "Approved" else "Declined"} ${agentSpec?.label ?: targetMsg.agent} (phone): ${card.exactAction}",
            replyTo = messageId,
            targetAgent = targetMsg.agent,
            ts = 1000L + updatedMessages.size + 1L
        )
        val nextState = state.copy(
            agents = updatedAgents,
            messages = updatedMessages + statusMsg,
            refusalHint = ""
        )
        return nextState.copy(targetAgent = suggestTarget(nextState))
    }

    fun messageHeaderLabel(message: WorkspaceMessage, agents: Map<String, AgentSpec>): String {
        if (message.agent == "person") return "You"
        val senderLabel = agents[message.agent]?.label ?: message.agent
        val target = message.targetAgent?.takeIf { it.isNotBlank() }
        return if (target != null) {
            val targetLabel = agents[target]?.label ?: target
            "${senderLabel.uppercase(Locale.US)} \u2192 ${targetLabel.uppercase(Locale.US)}"
        } else {
            senderLabel
        }
    }

    fun parseTurnDiff(obj: JSONObject?): TurnDiffData? {
        if (obj == null) return null
        val filesArr = obj.optJSONArray("files")
        val files = if (filesArr != null) {
            (0 until filesArr.length()).mapNotNull { idx ->
                val f = filesArr.optJSONObject(idx) ?: return@mapNotNull null
                val hunksArr = f.optJSONArray("hunks")
                val hunks = if (hunksArr != null) {
                    (0 until hunksArr.length()).mapNotNull { hIdx ->
                        val h = hunksArr.optJSONObject(hIdx) ?: return@mapNotNull null
                        val linesArr = h.optJSONArray("lines")
                        val lines = if (linesArr != null) {
                            (0 until linesArr.length()).map { linesArr.optString(it, "") }
                        } else emptyList()
                        DiffHunkData(
                            header = h.optString("header", ""),
                            lines = lines
                        )
                    }
                } else emptyList()
                DiffFileData(
                    path = f.optString("path", ""),
                    status = f.optString("status", "modified"),
                    added = f.optInt("added", 0),
                    removed = f.optInt("removed", 0),
                    binary = f.optBoolean("binary", false),
                    hunks = hunks
                )
            }
        } else emptyList()
        return TurnDiffData(
            files = files,
            added = obj.optInt("added", 0),
            removed = obj.optInt("removed", 0),
            truncated = obj.optBoolean("truncated", false)
        )
    }

    fun diffChipText(diff: TurnDiffData): String {
        val count = diff.files.size
        val noun = if (count == 1) "file" else "files"
        return "$count $noun changed  +${diff.added}  \u2212${diff.removed}"
    }

    fun diffChipText(message: WorkspaceMessage): String? = message.diff?.let(::diffChipText)

    fun formatHunkQuote(path: String, hunk: DiffHunkData): String {
        val changed = hunk.lines
            .filter { it.startsWith("+") || it.startsWith("-") }
            .take(3)
        return buildString {
            append("About ")
            append(path)
            append(" ")
            append(hunk.header)
            append(":\n")
            for (line in changed) {
                append("> ")
                append(line)
                append("\n")
            }
            append("\n")
        }
    }

    fun parseSessionEntry(obj: JSONObject): AgentSessionData {
        val usageObj = obj.optJSONObject("usage")
        val usage = if (usageObj != null) {
            SessionUsageData(
                model = usageObj.optString("model", ""),
                contextTokens = usageObj.optInt("context_tokens", 0),
                contextWindow = if (usageObj.has("context_window") && !usageObj.isNull("context_window")) {
                    usageObj.optInt("context_window")
                } else null,
                percent = if (usageObj.has("percent") && !usageObj.isNull("percent")) {
                    usageObj.optInt("percent")
                } else null,
                turnTokens = if (usageObj.has("turn_tokens") && !usageObj.isNull("turn_tokens")) {
                    usageObj.optInt("turn_tokens")
                } else null,
                ts = usageObj.optDouble("ts", 0.0)
            )
        } else null
        val lastTs = if (obj.has("last_ts") && !obj.isNull("last_ts")) obj.optDouble("last_ts") else null
        return AgentSessionData(
            agent = obj.optString("agent", ""),
            name = obj.optString("name", ""),
            state = obj.optString("state", "offline"),
            lastTs = lastTs,
            usage = usage
        )
    }

    fun parseSessionsJson(json: JSONObject): List<AgentSessionData> {
        val arr = json.optJSONArray("sessions") ?: return emptyList()
        return (0 until arr.length()).mapNotNull { idx ->
            arr.optJSONObject(idx)?.let(::parseSessionEntry)
        }
    }

    fun sessionStateWord(state: String): String = when (state.lowercase(Locale.US)) {
        "working" -> "working"
        "ready" -> "ready"
        "idle" -> "idle"
        else -> "offline"
    }

    fun formatLastActive(lastTs: Double?, nowSec: Long): String {
        if (lastTs == null || lastTs <= 0.0) return "never active"
        val elapsedSec = maxOf(0L, nowSec - lastTs.toLong())
        val mins = elapsedSec / 60L
        return "last active $mins min ago"
    }

    fun formatTokenCount(tokens: Int): String {
        return if (tokens >= 1000) "${Math.round(tokens / 1000.0)}k" else "$tokens"
    }

    fun displayModelLabel(model: String): String {
        val clean = model.trim()
        if (clean.isEmpty()) return "Model"
        return clean.split("-", "_", "/").filter { it.isNotBlank() }.joinToString(" ") { part ->
            part.replaceFirstChar { if (it.isLowerCase()) it.titlecase(Locale.US) else it.toString() }
        }
    }

    fun formatUsageLine(usage: SessionUsageData?): String {
        if (usage == null) return "usage not reported"
        val label = displayModelLabel(usage.model)
        return if (usage.percent != null) {
            "$label \u00b7 ${usage.percent}% of context"
        } else {
            "$label \u00b7 ${formatTokenCount(usage.contextTokens)} tokens in context"
        }
    }

    fun filterMessagesForAgent(messages: List<WorkspaceMessage>, agentId: String?): List<WorkspaceMessage> {
        if (agentId == null) return messages
        return messages.filter { msg ->
            msg.agent == agentId || (msg.agent == "person" && msg.targetAgent == agentId)
        }
    }

    fun validateSessionName(raw: String): String? {
        if (raw.contains('\n') || raw.contains('\r')) return null
        val trimmed = raw.trim()
        if (trimmed.isEmpty() || trimmed.length > 40) return null
        return trimmed
    }

    fun gitStatusLetter(status: String): String = when (status.lowercase(Locale.US)) {
        "added" -> "A"
        "modified" -> "M"
        "deleted" -> "D"
        "renamed" -> "R"
        "untracked" -> "?"
        "conflict" -> "!"
        else -> "~"
    }

    fun gitBranchSummary(status: GitStatusData): String {
        val b = status.branch ?: return "not on a branch"
        val up = status.upstream ?: "no upstream"
        return "$b \u00b7 \u2191${status.ahead} \u2193${status.behind} \u00b7 $up"
    }

    fun gitBusyLine(busyAgents: List<String>): String? {
        val clean = busyAgents.map { it.trim() }.filter { it.isNotEmpty() }
        if (clean.isEmpty()) return null
        return if (clean.size == 1) {
            "${clean[0]} is still working - its changes may be half done."
        } else {
            "${clean.joinToString(", ")} are still working - their changes may be half done."
        }
    }

    fun gitTotalFileCount(status: GitStatusData): Int = status.files.size + status.moreFiles

    private fun filesWord(count: Int): String = if (count == 1) "file" else "files"

    fun gitFilesToCommitLine(count: Int): String = "$count ${filesWord(count)} to commit"

    fun gitCommitButtonLabel(count: Int, busy: Boolean): String =
        if (busy) "Committing..." else "Commit $count ${filesWord(count)}"

    fun canSubmitGitCommit(status: GitStatusData?, message: String): Boolean {
        return status != null && !status.clean && message.isNotBlank()
    }

    fun gitErrorLine(code: String?, serverMessage: String? = null): String {
        val msg = serverMessage?.trim().orEmpty()
        return when (code) {
            "no_project" -> "No project folder is set in Ohm1 on your PC."
            "git_missing" -> "git is not installed on your PC."
            "not_a_repo" -> "The project folder on your PC is not a git repository."
            "detached" -> "HEAD is detached — switch to a branch on your PC first."
            "nothing_to_commit" -> "Working tree is clean — nothing to commit."
            "empty_message" -> "Enter a commit message first."
            "changed" -> "Files changed since you looked - here is the new list."
            "nothing_to_push" -> "Nothing to push — branch is already up to date."
            "no_remote" -> msg.ifEmpty { "No git remote is configured for this repository." }
            "git_failed" -> msg.ifEmpty { "git failed on your PC." }
            else -> msg.ifEmpty { "Git request failed." }
        }
    }

    fun parseGitStatusJson(json: JSONObject): GitStatusData {
        val branchRaw = json.opt("branch")
        val branch = if (branchRaw == null || branchRaw == JSONObject.NULL) null else branchRaw.toString().takeIf { it.isNotEmpty() }
        val upstreamRaw = json.opt("upstream")
        val upstream = if (upstreamRaw == null || upstreamRaw == JSONObject.NULL) null else upstreamRaw.toString().takeIf { it.isNotEmpty() }
        val filesArr = json.optJSONArray("files") ?: JSONArray()
        val files = (0 until filesArr.length()).mapNotNull { i ->
            val obj = filesArr.optJSONObject(i) ?: return@mapNotNull null
            GitFileChange(
                path = obj.optString("path", ""),
                status = obj.optString("status", "modified")
            )
        }
        val busyArr = json.optJSONArray("busy_agents") ?: JSONArray()
        val busy = (0 until busyArr.length()).mapNotNull { i ->
            busyArr.optString(i, "").takeIf { it.isNotEmpty() }
        }
        return GitStatusData(
            branch = branch,
            upstream = upstream,
            ahead = json.optInt("ahead", 0),
            behind = json.optInt("behind", 0),
            files = files,
            moreFiles = json.optInt("more_files", 0),
            clean = json.optBoolean("clean", files.isEmpty()),
            token = json.optString("token", ""),
            busyAgents = busy
        )
    }

    fun parseGitPushPreviewJson(json: JSONObject): GitPushPreviewData {
        val upstreamRaw = json.opt("upstream")
        val upstream = if (upstreamRaw == null || upstreamRaw == JSONObject.NULL) null else upstreamRaw.toString().takeIf { it.isNotEmpty() }
        val commitsArr = json.optJSONArray("commits") ?: JSONArray()
        val commits = (0 until commitsArr.length()).mapNotNull { i ->
            val obj = commitsArr.optJSONObject(i) ?: return@mapNotNull null
            GitCommitEntry(
                short = obj.optString("short", ""),
                subject = obj.optString("subject", "")
            )
        }
        return GitPushPreviewData(
            branch = json.optString("branch", ""),
            remote = json.optString("remote", ""),
            upstream = upstream,
            commandText = json.optString("command_text", ""),
            commits = commits,
            moreCommits = json.optInt("more_commits", 0),
            token = json.optString("token", "")
        )
    }
}

data class GitFileChange(
    val path: String,
    val status: String
)

data class GitStatusData(
    val branch: String?,
    val upstream: String?,
    val ahead: Int,
    val behind: Int,
    val files: List<GitFileChange>,
    val moreFiles: Int,
    val clean: Boolean,
    val token: String,
    val busyAgents: List<String> = emptyList()
)

data class GitCommitEntry(
    val short: String,
    val subject: String
)

data class GitPushPreviewData(
    val branch: String,
    val remote: String,
    val upstream: String?,
    val commandText: String,
    val commits: List<GitCommitEntry>,
    val moreCommits: Int,
    val token: String
)

sealed class GitCommitOutcome {
    data class Committed(val short: String, val subject: String, val files: Int) : GitCommitOutcome()
    data class Changed(val status: GitStatusData, val message: String) : GitCommitOutcome()
    data class Failed(val code: String, val message: String) : GitCommitOutcome()
}

sealed class GitPushOutcome {
    data class Pushed(val commandText: String, val pushed: Int) : GitPushOutcome()
    data class Changed(val preview: GitPushPreviewData, val message: String) : GitPushOutcome()
    data class Failed(val code: String, val message: String) : GitPushOutcome()
}
