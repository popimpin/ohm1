package com.ohm.alnoe

import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private val InterTight = FontFamily(
    Font(R.font.inter_tight_400, FontWeight.Normal),
    Font(R.font.inter_tight_600, FontWeight.SemiBold),
    Font(R.font.inter_tight_700, FontWeight.Bold)
)

private val JetBrainsMono = FontFamily(
    Font(R.font.jetbrains_mono_400, FontWeight.Normal),
    Font(R.font.jetbrains_mono_700, FontWeight.Bold)
)

const val INTERCEPTION_HINT = "The PC's certificate doesn't match the one you paired with. Antivirus web protection (for example Norton Web Shield) can cause this: add an exception for Ohm1, then retry. Nothing was sent."

private fun securityFailure(error: Throwable): Pair<String, String>? = when {
    error.tlsPinMismatch() -> "Connection intercepted" to INTERCEPTION_HINT
    error is NotYourPcException -> "Not your PC" to "The response signature did not match your PC. Nothing more was sent."
    else -> null
}

/** Material 3 has no defaultFontFamily; set Inter Tight on every text style instead. */
private fun interTightTypography(): Typography {
    val b = Typography()
    return Typography(
        displayLarge = b.displayLarge.copy(fontFamily = InterTight), displayMedium = b.displayMedium.copy(fontFamily = InterTight),
        displaySmall = b.displaySmall.copy(fontFamily = InterTight), headlineLarge = b.headlineLarge.copy(fontFamily = InterTight),
        headlineMedium = b.headlineMedium.copy(fontFamily = InterTight), headlineSmall = b.headlineSmall.copy(fontFamily = InterTight),
        titleLarge = b.titleLarge.copy(fontFamily = InterTight), titleMedium = b.titleMedium.copy(fontFamily = InterTight),
        titleSmall = b.titleSmall.copy(fontFamily = InterTight), bodyLarge = b.bodyLarge.copy(fontFamily = InterTight),
        bodyMedium = b.bodyMedium.copy(fontFamily = InterTight), bodySmall = b.bodySmall.copy(fontFamily = InterTight),
        labelLarge = b.labelLarge.copy(fontFamily = InterTight), labelMedium = b.labelMedium.copy(fontFamily = InterTight),
        labelSmall = b.labelSmall.copy(fontFamily = InterTight),
    )
}

class MainActivity : ComponentActivity() {
    // Sprint 32: while the cockpit is on screen the watcher stays quiet - you can already see it.
    override fun onResume() {
        super.onResume()
        WatchService.appVisible = true
    }

    override fun onPause() {
        WatchService.appVisible = false
        super.onPause()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme(typography = interTightTypography()) {
            val context = LocalContext.current
            val scope = rememberCoroutineScope()
            var paired by remember { mutableStateOf(DeviceKeyStore.load(context)) }
            var hintShown by remember { mutableStateOf(MoreWithOhmPrefs.shown(context)) }
            var hintDismissed by remember { mutableStateOf(MoreWithOhmPrefs.dismissed(context)) }
            var secondPcHint by remember { mutableStateOf<Hint?>(null) }
            // Sprint 32: once paired, keep watching in the background so an agent never sits stuck waiting on you.
            val notifyPermission = rememberLauncherForActivityResult(
                androidx.activity.result.contract.ActivityResultContracts.RequestPermission()
            ) { WatchService.start(context) }
            LaunchedEffect(paired?.serverId) {
                paired?.serverId?.let { MoreWithOhmPrefs.rememberServerId(context, it) }
                if (paired != null) {
                    val needsAsk = android.os.Build.VERSION.SDK_INT >= 33 &&
                        androidx.core.content.ContextCompat.checkSelfPermission(
                            context, android.Manifest.permission.POST_NOTIFICATIONS
                        ) != android.content.pm.PackageManager.PERMISSION_GRANTED
                    if (needsAsk) notifyPermission.launch(android.Manifest.permission.POST_NOTIFICATIONS)
                    else WatchService.start(context)
                } else {
                    WatchService.stop(context)
                }
            }
            var pairNotice by remember { mutableStateOf("") }
            var reconnectTick by remember { mutableIntStateOf(0) }
            var isDaylight by remember { mutableStateOf(false) }
            // Daylight: dark status/navigation bar icons, or they vanish white-on-white (seen on the Fold).
            SideEffect {
                val bars = androidx.core.view.WindowCompat.getInsetsController(window, window.decorView)
                bars.isAppearanceLightStatusBars = isDaylight
                bars.isAppearanceLightNavigationBars = isDaylight
            }

            val fallbackAgents = remember {
                val raw = context.assets.open("agents.json").bufferedReader().use { it.readText() }
                WorkspaceEngine.parseAgentsJson(raw)
            }
            var uiState by remember {
                mutableStateOf(
                    CockpitUiState(
                        isDaylight = false,
                        agents = fallbackAgents,
                        messages = emptyList(),
                        targetAgent = null,
                        targetKind = null,
                        selectedMsgId = null,
                        isOnline = false,
                        statusText = "Connecting..."
                    )
                )
            }
            var draft by remember { mutableStateOf("") }

            fun onClientError(error: Throwable, fallback: String) {
                val failure = securityFailure(error)
                if (failure != null) {
                    uiState = uiState.copy(
                        isDaylight = isDaylight,
                        isOnline = false,
                        statusText = failure.first,
                        offlineHint = failure.second
                    )
                } else {
                    uiState = uiState.copy(refusalHint = error.message ?: fallback)
                }
            }

            // Reconnect immediately when network changes
            DisposableEffect(context) {
                val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
                val cb = object : ConnectivityManager.NetworkCallback() {
                    override fun onAvailable(network: Network) {
                        reconnectTick += 1
                    }
                    override fun onLost(network: Network) {
                        reconnectTick += 1
                    }
                }
                runCatching { cm.registerDefaultNetworkCallback(cb) }
                onDispose { runCatching { cm.unregisterNetworkCallback(cb) } }
            }

            // Live long-poll loop when paired
            LaunchedEffect(paired, reconnectTick) {
                val session = paired ?: return@LaunchedEffect
                var sinceSeq = -1
                var identityChecked = false
                while (isActive) {
                    // Check the PC is the one we paired with BEFORE sending the device key to it.
                    if (!identityChecked) {
                        val idRes = withContext(Dispatchers.IO) { AlnoeClient.fetchServerId(session.baseUrl, session.tlsPin) }
                        val identityError = idRes.exceptionOrNull()
                        if (identityError != null) {
                            val failure = securityFailure(identityError)
                            if (failure != null) {
                                uiState = uiState.copy(isDaylight = isDaylight, messages = emptyList(), isOnline = false,
                                    statusText = failure.first, offlineHint = failure.second)
                                return@LaunchedEffect
                            }
                            uiState = uiState.copy(isDaylight = isDaylight, messages = emptyList(), isOnline = false,
                                statusText = "PC offline", offlineHint = "Waiting for PC workspace server...")
                            delay(2500L)
                            continue
                        }
                        val seenId = idRes.getOrThrow()
                        if (seenId != session.serverId) {
                            uiState = uiState.copy(isDaylight = isDaylight, messages = emptyList(), isOnline = false,
                                statusText = "Not your PC",
                                offlineHint = "Something else is answering at this address. Your phone did not send its key. Start Ohm on your PC, or re-pair.")
                            delay(5000L)
                            continue
                        }
                        identityChecked = true
                    }
                    val res = withContext(Dispatchers.IO) {
                        AlnoeClient.fetchStream(session, sinceSeq, waitSeconds = 15)
                    }
                    res.onSuccess { snap ->
                        sinceSeq = snap.seq
                        val sug = if (draft.isNotBlank()) {
                            runCatching {
                                WorkspaceEngine.suggestRoute(
                                    uiState.copy(agents = snap.agents, messages = snap.messages),
                                    draft
                                )
                            }.getOrNull() ?: snap.suggested
                        } else {
                            snap.suggested
                        }
                        val nextTarget = if (uiState.targetKind == "corrected" && uiState.targetAgent != null) {
                            uiState.targetAgent
                        } else {
                            sug.agent
                        }
                        val nextKind = if (uiState.targetKind == "corrected" && uiState.targetAgent != null) {
                            "corrected"
                        } else {
                            sug.kind
                        }
                        uiState = uiState.copy(
                            isDaylight = isDaylight,
                            agents = snap.agents.ifEmpty { fallbackAgents },
                            messages = snap.messages,
                            targetAgent = nextTarget,
                            targetKind = nextKind,
                            selectedMsgId = WorkspaceEngine.liveSelectedMsgId(uiState.selectedMsgId, snap.messages),
                            isOnline = true,
                            statusText = "Live",
                            serverSeq = snap.seq
                        )
                    }.onFailure { err ->
                        // Never wipe the pairing here: a 401 can come from a server that is not ours, or one started
                        // without its devices file. Only explicit unpair actions clear it.
                        sinceSeq = -1
                        identityChecked = false
                        val failure = securityFailure(err)
                        if (failure != null) {
                            uiState = uiState.copy(
                                isDaylight = isDaylight, messages = emptyList(), targetAgent = null, targetKind = null,
                                isOnline = false, statusText = failure.first, offlineHint = failure.second
                            )
                            return@LaunchedEffect
                        }
                        if (err is UnauthorizedException) {
                            uiState = uiState.copy(
                                isDaylight = isDaylight, messages = emptyList(), targetAgent = null, targetKind = null,
                                isOnline = false, statusText = "PC doesn't know this phone",
                                offlineHint = "Your PC answered but did not accept this phone. Your pairing is kept. Tap Re-pair to scan a new code."
                            )
                            delay(5000L)
                        } else {
                            uiState = uiState.copy(
                                isDaylight = isDaylight,
                                messages = emptyList(),
                                targetAgent = null,
                                targetKind = null,
                                isOnline = false,
                                statusText = "PC offline",
                                offlineHint = "Waiting for PC workspace server..."
                            )
                            delay(2500L)
                        }
                    }
                }
            }

            if (paired == null) {
                PairScreen(
                    isDaylight = isDaylight,
                    notice = pairNotice,
                    onToggleTheme = { isDaylight = !isDaylight },
                    onPaired = { session ->
                        val previousServerId = paired?.serverId ?: MoreWithOhmPrefs.lastServerId(context)
                        DeviceKeyStore.save(context, session)
                        MoreWithOhmPrefs.rememberServerId(context, session.serverId)
                        if (MoreWithOhm.isSecondPc(previousServerId, session.serverId)) {
                            val hint = MoreWithOhm.hintFor(Moment.SECOND_PC, hintShown, hintDismissed)
                            if (hint != null) {
                                hintShown = MoreWithOhmPrefs.markShown(context, Moment.SECOND_PC)
                                secondPcHint = hint
                            }
                        }
                        pairNotice = ""
                        paired = session
                        uiState = uiState.copy(statusText = "Connecting...", isOnline = false, messages = emptyList())
                        reconnectTick += 1
                    }
                )
            } else {
                val session = paired!!
                var sessionsList by remember(session) { mutableStateOf<List<AgentSessionData>>(emptyList()) }
                var gitStatus by remember(session) { mutableStateOf<GitStatusData?>(null) }
                var gitPushPreview by remember(session) { mutableStateOf<GitPushPreviewData?>(null) }
                var gitBusy by remember(session) { mutableStateOf(false) }
                var gitBanner by remember(session) { mutableStateOf("") }
                var gitError by remember(session) { mutableStateOf("") }
                var gitScreen by remember(session) { mutableStateOf("status") }

                fun refreshGitStatus(clearMessages: Boolean = true) {
                    if (!uiState.isOnline) {
                        gitError = "PC offline"
                        return
                    }
                    gitBusy = true
                    if (clearMessages) {
                        gitBanner = ""
                        gitError = ""
                    }
                    scope.launch {
                        val res = withContext(Dispatchers.IO) { AlnoeClient.fetchGitStatus(session) }
                        gitBusy = false
                        res.onSuccess { st -> gitStatus = st }
                            .onFailure { err ->
                                onClientError(err, "Git failed")
                                gitError = err.message ?: "Git status failed."
                            }
                    }
                }

                fun submitGitCommit(message: String, expect: String) {
                    if (!uiState.isOnline) {
                        gitError = "PC offline"
                        return
                    }
                    gitBusy = true
                    gitBanner = ""
                    gitError = ""
                    scope.launch {
                        val res = withContext(Dispatchers.IO) { AlnoeClient.commitGit(session, message, expect) }
                        gitBusy = false
                        res.onSuccess { out ->
                            when (out) {
                                is GitCommitOutcome.Committed -> {
                                    gitBanner = "Committed ${out.short}: ${out.subject}"
                                    gitScreen = "status"
                                    refreshGitStatus(clearMessages = false)
                                }
                                is GitCommitOutcome.Changed -> {
                                    gitStatus = out.status
                                    gitError = out.message
                                }
                                is GitCommitOutcome.Failed -> gitError = out.message
                            }
                        }.onFailure { err ->
                            onClientError(err, "Git commit failed")
                            gitError = err.message ?: "Commit failed."
                        }
                    }
                }

                fun openGitPushPreview() {
                    if (!uiState.isOnline) {
                        gitError = "PC offline"
                        return
                    }
                    gitBusy = true
                    gitBanner = ""
                    gitError = ""
                    scope.launch {
                        val res = withContext(Dispatchers.IO) { AlnoeClient.fetchGitPushPreview(session) }
                        gitBusy = false
                        res.onSuccess { prev ->
                            gitPushPreview = prev
                            gitScreen = "push"
                        }.onFailure { err ->
                            onClientError(err, "Push preview failed")
                            gitError = err.message ?: "Push preview failed."
                        }
                    }
                }

                fun submitGitPush(expect: String) {
                    if (!uiState.isOnline) {
                        gitError = "PC offline"
                        return
                    }
                    gitBusy = true
                    gitBanner = ""
                    gitError = ""
                    scope.launch {
                        val res = withContext(Dispatchers.IO) { AlnoeClient.pushGit(session, expect) }
                        gitBusy = false
                        res.onSuccess { out ->
                            when (out) {
                                is GitPushOutcome.Pushed -> {
                                    val unit = if (out.pushed == 1) "commit" else "commits"
                                    gitBanner = "Pushed ${out.pushed} $unit: ${out.commandText}"
                                    gitPushPreview = null
                                    gitScreen = "status"
                                    refreshGitStatus(clearMessages = false)
                                }
                                is GitPushOutcome.Changed -> {
                                    gitPushPreview = out.preview
                                    gitError = out.message
                                }
                                is GitPushOutcome.Failed -> gitError = out.message
                            }
                        }.onFailure { err ->
                            onClientError(err, "Git push failed")
                            gitError = err.message ?: "Push failed."
                        }
                    }
                }

                fun refreshSessions() {
                    if (!uiState.isOnline) return
                    scope.launch {
                        val res = withContext(Dispatchers.IO) { AlnoeClient.fetchSessions(session) }
                        res.onSuccess { list -> sessionsList = list }
                            .onFailure { err -> onClientError(err, "Sessions failed") }
                    }
                }
                CockpitScreen(
                    state = uiState.copy(isDaylight = isDaylight),
                    sessions = sessionsList,
                    draft = draft,
                    secondPcHint = secondPcHint,
                    hintShown = hintShown,
                    hintDismissed = hintDismissed,
                    onMarkHintShown = { moment ->
                        hintShown = MoreWithOhmPrefs.markShown(context, moment)
                    },
                    onDismissHint = { moment ->
                        hintDismissed = MoreWithOhmPrefs.markDismissed(context, moment)
                        if (moment == Moment.SECOND_PC) {
                            secondPcHint = null
                        }
                    },
                    onOpenHintUrl = { url ->
                        runCatching {
                            context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                        }
                    },
                    onRefreshSessions = { refreshSessions() },
                    gitStatus = gitStatus,
                    gitPushPreview = gitPushPreview,
                    gitBusy = gitBusy,
                    gitBanner = gitBanner,
                    gitError = gitError,
                    gitScreen = gitScreen,
                    onGitScreenChange = { next ->
                        gitScreen = next
                        gitError = ""
                    },
                    onRefreshGit = { refreshGitStatus(clearMessages = true) },
                    onCommitGit = { msg, exp -> submitGitCommit(msg, exp) },
                    onOpenPushPreview = { openGitPushPreview() },
                    onPushGit = { exp -> submitGitPush(exp) },
                    onSelectSession = { agentId ->
                        uiState = WorkspaceEngine.recordCorrection(uiState, draft, agentId).copy(
                            filterAgent = agentId
                        )
                    },
                    onRenameSession = { agentId, newName ->
                        scope.launch {
                            val res = withContext(Dispatchers.IO) {
                                AlnoeClient.renameSession(session, agentId, newName)
                            }
                            res.onSuccess { updated ->
                                sessionsList = sessionsList.map { if (it.agent == updated.agent) updated else it }
                            }.onFailure { err -> onClientError(err, "Rename failed") }
                        }
                    },
                    onDraftChange = { newDraft ->
                        draft = newDraft
                        val sug = runCatching { WorkspaceEngine.suggestRoute(uiState, newDraft) }.getOrNull()
                        val personPicked = uiState.targetKind == "corrected" && uiState.targetAgent != null
                        if (sug != null && (!personPicked || sug.kind == "direct")) {
                            uiState = uiState.copy(targetAgent = sug.agent, targetKind = sug.kind, refusalHint = "")
                        }
                    },
                    onToggleTheme = { isDaylight = !isDaylight },
                    onClear = {
                        if (uiState.isOnline) {
                            scope.launch {
                                val res = withContext(Dispatchers.IO) {
                                    AlnoeClient.clearStream(session)
                                }
                                res.onSuccess {
                                    uiState = uiState.copy(selectedMsgId = null, refusalHint = "")
                                    reconnectTick += 1
                                }.onFailure { err -> onClientError(err, "Clear failed") }
                            }
                        }
                    },
                    onSelectAll = { uiState = uiState.copy(filterAgent = null) },
                    onTapSpineAgent = { id ->
                        uiState = WorkspaceEngine.recordCorrection(uiState, draft, id).copy(
                            filterAgent = if (uiState.filterAgent == id) null else id
                        )
                        scope.launch {
                            val res = withContext(Dispatchers.IO) { AlnoeClient.tapAgent(session, id, draft) }
                            res.onFailure { err -> onClientError(err, "Route failed") }
                        }
                    },
                    onTapMessage = { msg ->
                        if (msg.agent != "person") {
                            uiState = uiState.copy(
                                targetAgent = msg.agent,
                                targetKind = "corrected",
                                selectedMsgId = msg.id,
                                refusalHint = ""
                            )
                        }
                    },
                    onQuoteHunk = { msg, file, hunk ->
                        if (msg.agent != "person") {
                            uiState = uiState.copy(
                                targetAgent = msg.agent,
                                targetKind = "corrected",
                                selectedMsgId = msg.id,
                                refusalHint = ""
                            )
                        }
                        draft = WorkspaceEngine.formatHunkQuote(file.path, hunk)
                    },
                    onClearTarget = {
                        uiState = uiState.copy(targetAgent = null, targetKind = null, selectedMsgId = null, refusalHint = "")
                    },
                    onSend = {
                        val trimmed = draft.trim()
                        val target = uiState.targetAgent
                        if (trimmed.isNotEmpty() && target == null) {
                            uiState = uiState.copy(refusalHint = "Tap an agent box on the left to choose who gets this.")
                        }
                        if (trimmed.isNotEmpty() && target != null && uiState.isOnline) {
                            val replyToId = WorkspaceEngine.replyToFor(target, uiState.selectedMsgId, uiState.messages)
                            scope.launch {
                                val res = withContext(Dispatchers.IO) {
                                    AlnoeClient.sendReply(
                                        session,
                                        trimmed,
                                        targetAgent = target,
                                        shownTarget = target,
                                        replyTo = replyToId
                                    )
                                }
                                res.onSuccess { sug ->
                                    draft = ""
                                    uiState = uiState.copy(
                                        targetAgent = sug.agent,
                                        targetKind = sug.kind,
                                        selectedMsgId = null,
                                        refusalHint = ""
                                    )
                                    reconnectTick += 1
                                }.onFailure { err -> onClientError(err, "Send failed") }
                            }
                        } else if (!uiState.isOnline) {
                            uiState = uiState.copy(refusalHint = "PC offline — cannot send.")
                        }
                    },
                    onDecideCard = { msgId, approved ->
                        if (uiState.isOnline) {
                            scope.launch {
                                val res = withContext(Dispatchers.IO) {
                                    AlnoeClient.decideCard(session, msgId, approved)
                                }
                                res.onSuccess {
                                    reconnectTick += 1
                                }.onFailure { err -> onClientError(err, "Decision failed") }
                            }
                        }
                    },
                    onVoiceToggle = {
                        val nextVoice = !uiState.voiceActive
                        if (nextVoice && draft.isEmpty()) {
                            draft = if (uiState.targetAgent == "agy") "sprint-13" else "Run status check"
                        }
                        uiState = uiState.copy(voiceActive = nextVoice)
                    },
                    onQuickRun = {
                        draft = "git status"
                        uiState = uiState.copy(refusalHint = "")
                    },
                    onApproveNext = {
                        val pending = uiState.messages.firstOrNull { it.kind == "approval_card" && it.card?.resolution == null }
                        if (pending != null && uiState.isOnline) {
                            scope.launch {
                                val res = withContext(Dispatchers.IO) { AlnoeClient.decideCard(session, pending.id, true) }
                                res.onSuccess { reconnectTick += 1 }
                                res.onFailure { err -> onClientError(err, "Decision failed") }
                            }
                        } else {
                            uiState = uiState.copy(refusalHint = "No pending approval cards.")
                        }
                    },
                    onRetryConnection = { reconnectTick += 1 },
                    onUnpair = {
                        scope.launch {
                            val result = withContext(Dispatchers.IO) { AlnoeClient.forgetDevice(session) }
                            DeviceKeyStore.clear(context)
                            WatchService.stop(context)
                            pairNotice = if (result.isFailure) {
                                "Unpaired on this phone. Remove it on the PC too: Ohm1 PC > Paired phones."
                            } else {
                                ""
                            }
                            paired = null
                        }
                    }
                )
            }
            }
        }
    }
}

@Composable
fun PairScreen(
    isDaylight: Boolean,
    notice: String = "",
    onToggleTheme: () -> Unit,
    onPaired: (PairedSession) -> Unit
) {
    val bg = if (isDaylight) Color(0xFFF7F8FA) else Color(0xFF0B0E14)
    val surface = if (isDaylight) Color(0xFFFFFFFF) else Color(0xFF121722)
    val border = if (isDaylight) Color(0xFFD6DCE4) else Color(0xFF232B3A)
    val textCol = if (isDaylight) Color(0xFF14181F) else Color(0xFFE6EDF3)
    val mutedCol = if (isDaylight) Color(0xFF4A5566) else Color(0xFF9AA6B6)
    val accent = textCol
    val accentText = if (isDaylight) Color.White else Color(0xFF0B0E14)

    var baseUrl by remember { mutableStateOf("https://127.0.0.1:8765") }
    var nonce by remember { mutableStateOf("") }
    var qrPayloadText by remember { mutableStateOf("") }
    var errorMsg by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    var qrServerId by remember { mutableStateOf("") }
    var qrTlsPin by remember { mutableStateOf("") }

    fun submitPair(url: String, code: String, tlsPin: String) {
        if (url.isBlank() || code.isBlank()) {
            errorMsg = "Scan QR or enter PC URL and 60s code."
            return
        }
        if (tlsPin.isBlank()) {
            errorMsg = "This QR code has no TLS pin. Update Ohm1 on the PC and scan a new code."
            return
        }
        busy = true
        errorMsg = ""
        scope.launch {
            val res = withContext(Dispatchers.IO) {
                AlnoeClient.pairClaim(url, code, Build.MODEL ?: "Ohm1", tlsPin)
            }
            busy = false
            res.onSuccess { claim ->
                if (qrServerId.isNotEmpty() && qrServerId != claim.serverId) {
                    errorMsg = "The PC that answered is not the one in the QR code. Not paired."
                    return@onSuccess
                }
                onPaired(PairedSession(baseUrl = url.trim().trimEnd('/'), deviceId = claim.deviceId,
                    deviceKey = claim.deviceKey, serverId = claim.serverId, tlsPin = tlsPin.lowercase()))
            }.onFailure { err ->
                errorMsg = if (err.tlsPinMismatch()) {
                    "Connection intercepted\n$INTERCEPTION_HINT"
                } else {
                    err.message ?: "Pairing failed"
                }
            }
        }
    }

    val qrLauncher = rememberLauncherForActivityResult(ScanContract()) { result ->
        val raw = result.contents ?: return@rememberLauncherForActivityResult
        qrPayloadText = raw
        val parsed = runCatching { JSONObject(raw) }.getOrNull()
        if (parsed != null) {
            val u = parsed.optString("base_url")
            val n = parsed.optString("bootstrap_nonce")
            if (u.isNotEmpty() && n.isNotEmpty()) {
                baseUrl = u
                nonce = n
                qrServerId = parsed.optString("server_id", "")
                qrTlsPin = parsed.optString("tls_pin", "")
                submitPair(u, n, qrTlsPin)
                return@rememberLauncherForActivityResult
            }
        }
        errorMsg = "Invalid QR payload"
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(bg)
            .statusBarsPadding()
            .navigationBarsPadding()
            .padding(20.dp),
        verticalArrangement = Arrangement.Center
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text("Ohm1", color = textCol, fontWeight = FontWeight.ExtraBold, fontSize = 24.sp)
            OutlinedButton(onClick = onToggleTheme, border = BorderStroke(1.dp, border)) {
                Text(if (isDaylight) "Dark" else "Daylight", color = textCol, fontSize = 12.sp)
            }
        }
        Spacer(Modifier.height(8.dp))
        Text("Pair with your PC workspace", color = mutedCol, fontSize = 13.sp)
        Spacer(Modifier.height(18.dp))

        Button(
            onClick = {
                val opts = ScanOptions().apply {
                    setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                    setPrompt("Scan Ohm1 QR from PC terminal")
                    setBeepEnabled(false)
                    setOrientationLocked(false)
                }
                qrLauncher.launch(opts)
            },
                colors = ButtonDefaults.buttonColors(containerColor = accent, contentColor = accentText),
            modifier = Modifier.fillMaxWidth().height(48.dp)
        ) {
            Text("Scan QR Code", fontWeight = FontWeight.ExtraBold, fontSize = 14.sp)
        }

        Spacer(Modifier.height(16.dp))
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(12.dp))
                .background(surface)
                .border(1.dp, border, RoundedCornerShape(12.dp))
                .padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            Text("Or paste QR JSON / enter code", color = mutedCol, fontSize = 11.sp, fontWeight = FontWeight.Bold)
            val tfColors = OutlinedTextFieldDefaults.colors(
                focusedTextColor = textCol,
                unfocusedTextColor = textCol,
                focusedLabelColor = accent,
                unfocusedLabelColor = mutedCol,
                focusedBorderColor = accent,
                unfocusedBorderColor = border
            )
            OutlinedTextField(
                value = qrPayloadText,
                onValueChange = { raw ->
                    qrPayloadText = raw
                    runCatching { JSONObject(raw) }.getOrNull()?.let { obj ->
                        obj.optString("base_url").takeIf { it.isNotEmpty() }?.let { baseUrl = it }
                        obj.optString("bootstrap_nonce").takeIf { it.isNotEmpty() }?.let { nonce = it }
                        qrServerId = obj.optString("server_id", "")
                        qrTlsPin = obj.optString("tls_pin", "")
                    }
                },
                label = { Text("QR JSON (optional)", fontSize = 11.sp) },
                singleLine = true,
                colors = tfColors,
                modifier = Modifier.fillMaxWidth()
            )
            OutlinedTextField(
                value = baseUrl,
                onValueChange = { baseUrl = it },
                label = { Text("PC URL", fontSize = 11.sp) },
                singleLine = true,
                colors = tfColors,
                modifier = Modifier.fillMaxWidth()
            )
            OutlinedTextField(
                value = nonce,
                onValueChange = { nonce = it },
                label = { Text("60s Bootstrap Code", fontSize = 11.sp) },
                singleLine = true,
                colors = tfColors,
                modifier = Modifier.fillMaxWidth()
            )
            Button(
                onClick = { submitPair(baseUrl, nonce, qrTlsPin) },
                enabled = !busy,
                modifier = Modifier.fillMaxWidth()
            ) {
                Text(if (busy) "Pairing..." else "Pair with PC", fontWeight = FontWeight.Bold)
            }
        }

        if (errorMsg.isNotEmpty()) {
            Spacer(Modifier.height(10.dp))
            Text(errorMsg, color = if (isDaylight) Color(0xFFC93C37) else Color(0xFFF2555A), fontSize = 12.sp, fontWeight = FontWeight.Bold)
        }
        if (notice.isNotEmpty()) {
            Spacer(Modifier.height(10.dp))
            Text(notice, color = textCol, fontSize = 12.sp, fontWeight = FontWeight.Bold)
        }
    }
}

private fun parseHexColor(hex: String): Color {
    val clean = hex.removePrefix("#")
    val rgb = clean.toLong(16)
    return Color(0xFF000000L or rgb)
}

private data class CockpitTokens(
    val surface: Color, val surface2: Color, val surface3: Color,
    val text: Color, val dim: Color, val faint: Color, val border: Color,
    val button: Color, val buttonText: Color, val ok: Color, val danger: Color,
    val diffAdd: Color, val diffDel: Color
)

private fun cockpitTokens(daylight: Boolean) = if (daylight) {
    CockpitTokens(
        Color(0xFFF7F8FA), Color(0xFFFFFFFF), Color(0xFFEEF1F5),
        Color(0xFF14181F), Color(0xFF4A5566), Color(0xFF7A8595), Color(0xFFD6DCE4),
        Color(0xFF14181F), Color.White, Color(0xFF1A7F37), Color(0xFFC93C37),
        Color(0xFF116329), Color(0xFFB91C1C)
    )
} else {
    CockpitTokens(
        Color(0xFF0B0E14), Color(0xFF121722), Color(0xFF1A2130),
        Color(0xFFE6EDF3), Color(0xFF9AA6B6), Color(0xFF5E6B7D), Color(0xFF232B3A),
        Color(0xFFE6EDF3), Color(0xFF0B0E14), Color(0xFF3FB950), Color(0xFFF2555A),
        Color(0xFF3FB950), Color(0xFFFF7B72)
    )
}

private fun messageTime(timestamp: Long): String {
    if (timestamp <= 0L) return ""
    val millis = if (timestamp < 100_000_000_000L) timestamp * 1000L else timestamp
    return SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date(millis))
}

private sealed interface MarkdownBlock {
    data class TextLine(val text: String) : MarkdownBlock
    data class ListLine(val marker: String, val text: String) : MarkdownBlock
    data class CodeBlock(val code: String) : MarkdownBlock
}

private fun parseMarkdown(content: String): List<MarkdownBlock> {
    val blocks = mutableListOf<MarkdownBlock>()
    val fencedLines = mutableListOf<String>()
    var fenced = false
    content.replace("\r\n", "\n").split('\n').forEach { rawLine ->
        if (rawLine.trim().startsWith("```")) {
            if (fenced) blocks.add(MarkdownBlock.CodeBlock(fencedLines.joinToString("\n")))
            fencedLines.clear()
            fenced = !fenced
            return@forEach
        }
        if (fenced) {
            fencedLines.add(rawLine)
            return@forEach
        }
        val unordered = Regex("^\\s*-\\s+(.*)$").find(rawLine)
        val ordered = Regex("^\\s*(\\d+)\\.\\s+(.*)$").find(rawLine)
        when {
            unordered != null -> blocks.add(MarkdownBlock.ListLine("•", unordered.groupValues[1]))
            ordered != null -> blocks.add(MarkdownBlock.ListLine("${ordered.groupValues[1]}.", ordered.groupValues[2]))
            rawLine.isNotBlank() -> blocks.add(MarkdownBlock.TextLine(rawLine.trim()))
        }
    }
    if (fenced) blocks.add(MarkdownBlock.CodeBlock(fencedLines.joinToString("\n")))
    return blocks
}

private fun inlineMarkdown(text: String, codeBackground: Color): AnnotatedString = buildAnnotatedString {
    var cursor = 0
    while (cursor < text.length) {
        val boldStart = text.indexOf("**", cursor)
        val codeStart = text.indexOf('`', cursor)
        val next = listOf(boldStart, codeStart).filter { it >= 0 }.minOrNull()
        if (next == null) {
            append(text.substring(cursor))
            break
        }
        append(text.substring(cursor, next))
        if (next == codeStart) {
            val close = text.indexOf('`', codeStart + 1)
            val end = if (close >= 0) close else text.length
            withStyle(SpanStyle(fontFamily = JetBrainsMono, fontSize = 12.sp, background = codeBackground)) {
                append(text.substring(codeStart + 1, end))
            }
            cursor = if (close >= 0) close + 1 else text.length
        } else {
            val close = text.indexOf("**", boldStart + 2)
            val end = if (close >= 0) close else text.length
            withStyle(SpanStyle(fontWeight = FontWeight.Bold)) { append(text.substring(boldStart + 2, end)) }
            cursor = if (close >= 0) close + 2 else text.length
        }
    }
}

@Composable
private fun AgentMarkdown(content: String, tokens: CockpitTokens) {
    val blocks = remember(content) { parseMarkdown(content) }
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        blocks.forEach { block ->
            when (block) {
                is MarkdownBlock.CodeBlock -> Text(
                    block.code, color = tokens.text, fontFamily = JetBrainsMono, fontSize = 12.sp, lineHeight = 18.sp,
                    modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(6.dp)).background(tokens.surface3)
                        .padding(horizontal = 8.dp, vertical = 6.dp)
                )
                is MarkdownBlock.ListLine -> Row(horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                    Text(block.marker, color = tokens.dim, fontSize = 13.sp, fontFamily = JetBrainsMono)
                    Text(
                        inlineMarkdown(block.text, tokens.surface3), color = tokens.text, fontSize = 13.sp,
                        lineHeight = 18.sp, modifier = Modifier.weight(1f)
                    )
                }
                is MarkdownBlock.TextLine -> Text(
                    inlineMarkdown(block.text, tokens.surface3), color = tokens.text, fontSize = 13.sp, lineHeight = 18.sp
                )
            }
        }
    }
}

@Composable
private fun AgentBadge(badge: String, colour: Color, fontSize: androidx.compose.ui.unit.TextUnit = 9.5.sp) {
    Box(
        modifier = Modifier.clip(RoundedCornerShape(4.dp)).background(colour.copy(alpha = 0.18f))
            .padding(horizontal = 5.dp, vertical = 2.dp)
    ) {
        Text(badge, color = colour, fontFamily = JetBrainsMono, fontWeight = FontWeight.Bold, fontSize = fontSize)
    }
}

@Composable
private fun MessageHeader(
    badge: String, name: String, kind: String, timestamp: Long, colour: Color, tokens: CockpitTokens
) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(bottom = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        AgentBadge(badge, colour)
        Text(name, color = colour, fontWeight = FontWeight.Bold, fontSize = 12.sp)
        val kindWord = when (kind) {
            "say" -> ""
            "approval_card" -> "approval"
            else -> kind
        }
        if (kindWord.isNotEmpty()) Text(kindWord, color = tokens.dim, fontSize = 11.sp)
        Spacer(Modifier.weight(1f))
        Text(
            messageTime(timestamp), color = tokens.faint, fontFamily = JetBrainsMono, fontSize = 10.sp,
            textAlign = TextAlign.End
        )
    }
}

@Composable
private fun PlanChecklist(steps: List<PlanStepData>, agentColour: Color, tokens: CockpitTokens) {
    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
        steps.forEach { step ->
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                val completed = step.status == "completed"
                val inProgress = step.status == "inProgress"
                val squareColour = if (completed) tokens.ok else if (inProgress) agentColour else tokens.faint
                Box(
                    modifier = Modifier.size(14.dp).clip(RoundedCornerShape(4.dp))
                        .border(1.5.dp, squareColour, RoundedCornerShape(4.dp))
                ) {
                    if (completed) Box(Modifier.fillMaxSize().background(tokens.ok))
                    if (inProgress) Box(Modifier.fillMaxHeight().width(7.dp).background(agentColour))
                }
                Text(
                    step.step, color = if (completed) tokens.dim else tokens.text, fontSize = 12.5.sp,
                    textDecoration = if (completed) TextDecoration.LineThrough else TextDecoration.None
                )
            }
        }
    }
}
@Composable
private fun CommandResult(result: WorkspaceResultData, agentColour: Color, tokens: CockpitTokens, messageId: String) {
    var expanded by remember(messageId) { mutableStateOf(false) }
    val succeeded = result.exitCode == 0
    val seconds = (result.durationMs ?: 0L) / 1000.0
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        Text(
            if (succeeded) "✓ Ran" else "✗ Failed",
            color = if (succeeded) tokens.ok else tokens.danger,
            fontFamily = JetBrainsMono, fontWeight = FontWeight.Bold, fontSize = 12.sp, maxLines = 1
        )
        Text(
            result.command.ifBlank { "Command" }, color = tokens.text, fontFamily = JetBrainsMono, fontSize = 12.sp,
            maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f)
        )
        Text(
            "exit ${result.exitCode ?: "—"} · ${String.format(Locale.US, "%.1f", seconds)} s",
            color = tokens.faint, fontFamily = JetBrainsMono, fontSize = 10.sp, maxLines = 1
        )
    }
    val outputLines = if (expanded) result.full else result.tail
    if (outputLines.isNotEmpty()) {
        Text(
            outputLines.joinToString("\n"), color = tokens.dim, fontFamily = JetBrainsMono,
            fontSize = 11.5.sp, lineHeight = 17.sp,
            modifier = Modifier.fillMaxWidth().padding(top = 5.dp)
                .drawBehind { drawRect(tokens.border, size = size.copy(width = 2.dp.toPx())) }
                .padding(start = 8.dp)
        )
    }
    if (result.full.isNotEmpty()) {
        Text(
            if (expanded) "Hide output" else "Show output (${result.full.size} lines)",
            color = agentColour, fontSize = 11.sp, fontWeight = FontWeight.SemiBold,
            modifier = Modifier.padding(top = 4.dp).clickable { expanded = !expanded }
        )
    }
}

@Composable
private fun FileResults(files: List<FileResultData>, tokens: CockpitTokens) {
    Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
        files.forEach { file ->
            val (prefix, prefixColour) = when (file.kind) {
                "add" -> "＋ Added" to tokens.ok
                "delete" -> "− Deleted" to tokens.danger
                else -> "~ Changed" to tokens.dim
            }
            val counts = buildList {
                if (file.added != 0) add("+${file.added}")
                if (file.removed != 0) add("−${file.removed}")
            }.joinToString(" ")
            Row(
                modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp)
            ) {
                Text(prefix, color = prefixColour, fontFamily = JetBrainsMono, fontWeight = FontWeight.Bold, fontSize = 12.sp)
                Text(
                    file.path, color = tokens.text, fontFamily = JetBrainsMono, fontSize = 12.sp,
                    maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f)
                )
                Text(counts, color = tokens.faint, fontFamily = JetBrainsMono, fontSize = 11.sp)
            }
        }
    }
}

@Composable
private fun ApprovalMessage(
    message: WorkspaceMessage, card: ApprovalCardData, badge: String, name: String,
    agentColour: Color, tokens: CockpitTokens, onTap: () -> Unit, onDecide: (Boolean) -> Unit
) {
    val shape = RoundedCornerShape(8.dp)
    Row(
        modifier = Modifier.fillMaxWidth().height(IntrinsicSize.Min).clip(shape).background(tokens.surface2)
            .border(1.dp, tokens.border, shape).clickable(onClick = onTap)
    ) {
        Box(Modifier.width(2.dp).fillMaxHeight().background(agentColour))
        Column(Modifier.weight(1f).padding(horizontal = 11.dp, vertical = 9.dp)) {
            MessageHeader(badge, name, message.kind, message.ts, agentColour, tokens)
            Text(card.readableAction, color = tokens.text, fontWeight = FontWeight.Bold, fontSize = 13.5.sp)
            if (card.whyStopped.isNotBlank()) {
                Text(card.whyStopped, color = tokens.dim, fontSize = 12.sp, modifier = Modifier.padding(top = 4.dp))
            }
            if (card.asksBecause.isNotEmpty()) {
                // Sprint 32: why THIS one waits for you while routine work runs by itself.
                Text(
                    "ASKS BECAUSE", color = Color(0xFFE0962F), fontSize = 9.5.sp,
                    fontWeight = FontWeight.SemiBold, letterSpacing = 0.6.sp, modifier = Modifier.padding(top = 6.dp)
                )
                card.asksBecause.forEach { reason ->
                    Text(reason, color = tokens.text, fontSize = 12.5.sp, modifier = Modifier.padding(top = 2.dp))
                }
            }
            Row(modifier = Modifier.padding(vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                if (card.target.isNotBlank()) {
                    // "this PC: C:\long\path\ohm1_live_ws" -> "this PC: ohm1_live_ws" (the full path crushed the risk pill)
                    val shortTarget = card.target.substringBefore(": ", "").let { label ->
                        val path = card.target.substringAfter(": ").trimEnd('\\', '/')
                        val folder = path.substringAfterLast('\\').substringAfterLast('/')
                        if (label.isNotEmpty()) "$label: $folder" else folder
                    }
                    Text(
                        shortTarget, color = tokens.dim, fontFamily = JetBrainsMono, fontWeight = FontWeight.SemiBold,
                        fontSize = 10.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false).clip(RoundedCornerShape(5.dp)).background(tokens.surface3)
                            .padding(horizontal = 6.dp, vertical = 2.dp)
                    )
                }
                val riskLevel = card.risk.lowercase(Locale.getDefault())
                val riskColour = when (riskLevel) { "low" -> tokens.dim; "medium" -> Color(0xFFE0962F); else -> tokens.danger }
                val riskBackground = when (riskLevel) {
                    "low" -> tokens.surface3; "medium" -> Color(0xFFF2A33A).copy(alpha = 0.22f); else -> tokens.danger.copy(alpha = 0.18f)
                }
                Text(
                    "RISK · ${card.risk.uppercase(Locale.getDefault())}", color = riskColour,
                    fontFamily = JetBrainsMono, fontWeight = FontWeight.SemiBold, fontSize = 10.sp, maxLines = 1, softWrap = false,
                    modifier = Modifier.clip(RoundedCornerShape(5.dp)).background(riskBackground)
                        .padding(horizontal = 6.dp, vertical = 2.dp)
                )
            }
            Text(
                "FULL COMMAND", color = tokens.faint, fontSize = 9.5.sp,
                fontWeight = FontWeight.SemiBold, letterSpacing = 0.6.sp
            )
            Text(
                card.exactAction, color = tokens.faint, fontFamily = JetBrainsMono,
                fontSize = 10.5.sp, lineHeight = 15.sp, modifier = Modifier.padding(top = 2.dp)
            )
            if (card.resolution != null) {
                val approved = card.resolution == "approved"
                Text(
                    "${card.resolution.uppercase(Locale.getDefault())} via phone",
                    color = if (approved) tokens.ok else tokens.danger,
                    fontFamily = JetBrainsMono, fontWeight = FontWeight.Bold, fontSize = 11.sp,
                    modifier = Modifier.padding(top = 9.dp)
                )
            } else {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(top = 9.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    Button(
                        onClick = { onDecide(true) }, shape = RoundedCornerShape(8.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = tokens.button, contentColor = tokens.buttonText),
                        modifier = Modifier.weight(1f)
                    ) { Text("Approve", fontWeight = FontWeight.Bold, fontSize = 13.sp) }
                    OutlinedButton(
                        onClick = { onDecide(false) }, shape = RoundedCornerShape(8.dp),
                        border = BorderStroke(1.dp, tokens.border),
                        colors = ButtonDefaults.outlinedButtonColors(containerColor = tokens.surface2, contentColor = tokens.text),
                        modifier = Modifier.weight(1f)
                    ) { Text("Decline", fontWeight = FontWeight.Bold, fontSize = 13.sp) }
                }
            }
        }
    }
}

/** Sprint 32: routine steps Ohm1's rule let run without asking - one slim row, tap to see each step. */
@Composable
private fun AutoRunRow(message: WorkspaceMessage, agentColour: Color, tokens: CockpitTokens) {
    var open by remember(message.id) { mutableStateOf(false) }
    val actions = message.autoActions.ifEmpty { listOfNotNull(message.card?.readableAction) }
    val summary = if (message.autoCount <= 1) "Ran without asking: ${actions.lastOrNull().orEmpty()}"
    else "Ran ${message.autoCount} routine steps without asking"
    Column(
        modifier = Modifier.fillMaxWidth().clickable { open = !open }
            .drawBehind { drawRect(agentColour.copy(alpha = 0.5f), size = size.copy(width = 2.dp.toPx())) }
            .padding(start = 10.dp, top = 2.dp, bottom = 2.dp)
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("✓ ", color = tokens.ok, fontSize = 11.sp, fontWeight = FontWeight.Bold)
            Text(
                summary, color = tokens.dim, fontSize = 11.5.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f)
            )
            if (message.autoCount > 1) {
                Text(if (open) "hide" else "show", color = tokens.faint, fontSize = 10.5.sp)
            }
        }
        if (open && message.autoCount > 1) {
            actions.forEach { a ->
                Text(
                    a, color = tokens.faint, fontFamily = JetBrainsMono, fontSize = 10.5.sp, maxLines = 2,
                    overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(start = 14.dp, top = 2.dp)
                )
            }
        }
    }
}

@Composable
private fun DiffChip(diff: TurnDiffData, tokens: CockpitTokens, onClick: () -> Unit) {
    val shape = RoundedCornerShape(6.dp)
    Row(
        modifier = Modifier
            .padding(top = 6.dp)
            .clip(shape)
            .background(tokens.surface2)
            .border(1.dp, tokens.border, shape)
            .clickable(onClick = onClick)
            .padding(horizontal = 8.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp)
    ) {
        val count = diff.files.size
        val noun = if (count == 1) "file" else "files"
        Text(
            "$count $noun changed",
            color = tokens.text,
            fontFamily = JetBrainsMono,
            fontWeight = FontWeight.SemiBold,
            fontSize = 11.5.sp
        )
        Text(
            "+${diff.added}",
            color = tokens.diffAdd,
            fontFamily = JetBrainsMono,
            fontWeight = FontWeight.Bold,
            fontSize = 11.5.sp
        )
        Text(
            "\u2212${diff.removed}",
            color = tokens.diffDel,
            fontFamily = JetBrainsMono,
            fontWeight = FontWeight.Bold,
            fontSize = 11.5.sp
        )
    }
}

@Composable
private fun DiffViewerDialog(
    message: WorkspaceMessage,
    diff: TurnDiffData,
    tokens: CockpitTokens,
    onDismiss: () -> Unit,
    onTapHunk: (DiffFileData, DiffHunkData) -> Unit
) {
    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false)
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .background(tokens.surface)
                .statusBarsPadding()
                .navigationBarsPadding()
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(tokens.surface2)
                    .padding(horizontal = 14.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        WorkspaceEngine.diffChipText(diff),
                        color = tokens.text,
                        fontFamily = JetBrainsMono,
                        fontWeight = FontWeight.Bold,
                        fontSize = 13.sp
                    )
                    Text(
                        "Tap a hunk to reply about it",
                        color = tokens.dim,
                        fontSize = 11.sp
                    )
                }
                TextButton(onClick = onDismiss) {
                    Text("Close", color = tokens.text, fontWeight = FontWeight.Bold)
                }
            }
            Box(Modifier.fillMaxWidth().height(1.dp).background(tokens.border))
            if (diff.truncated) {
                Text(
                    "Showing part of the change - the rest is on the PC",
                    color = tokens.dim,
                    fontSize = 12.sp,
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(tokens.surface3)
                        .padding(horizontal = 14.dp, vertical = 6.dp)
                )
            }
            LazyColumn(
                modifier = Modifier.weight(1f).fillMaxWidth().padding(horizontal = 12.dp),
                contentPadding = PaddingValues(vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                items(diff.files, key = { it.path }) { file ->
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(8.dp))
                            .background(tokens.surface2)
                            .border(1.dp, tokens.border, RoundedCornerShape(8.dp))
                    ) {
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .background(tokens.surface3)
                                .padding(horizontal = 10.dp, vertical = 7.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp)
                        ) {
                            Text(
                                file.path,
                                color = tokens.text,
                                fontFamily = JetBrainsMono,
                                fontWeight = FontWeight.Bold,
                                fontSize = 12.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f)
                            )
                            Text(
                                file.status,
                                color = tokens.dim,
                                fontFamily = JetBrainsMono,
                                fontSize = 10.5.sp
                            )
                            if (!file.binary) {
                                Text(
                                    "+${file.added}",
                                    color = tokens.diffAdd,
                                    fontFamily = JetBrainsMono,
                                    fontWeight = FontWeight.Bold,
                                    fontSize = 11.sp
                                )
                                Text(
                                    "\u2212${file.removed}",
                                    color = tokens.diffDel,
                                    fontFamily = JetBrainsMono,
                                    fontWeight = FontWeight.Bold,
                                    fontSize = 11.sp
                                )
                            }
                        }
                        if (file.binary) {
                            Text(
                                "binary file changed",
                                color = tokens.dim,
                                fontFamily = JetBrainsMono,
                                fontSize = 11.5.sp,
                                modifier = Modifier.padding(10.dp)
                            )
                        } else {
                            file.hunks.forEach { hunk ->
                                Column(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .clickable { onTapHunk(file, hunk) }
                                        .padding(vertical = 6.dp)
                                ) {
                                    Text(
                                        hunk.header,
                                        color = tokens.dim,
                                        fontFamily = JetBrainsMono,
                                        fontWeight = FontWeight.SemiBold,
                                        fontSize = 11.sp,
                                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 2.dp)
                                    )
                                    Column(
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .horizontalScroll(rememberScrollState())
                                            .padding(horizontal = 10.dp, vertical = 2.dp)
                                    ) {
                                        hunk.lines.forEach { line ->
                                            val lineColor = when {
                                                line.startsWith("+") -> tokens.diffAdd
                                                line.startsWith("-") -> tokens.diffDel
                                                else -> tokens.dim
                                            }
                                            Text(
                                                line,
                                                color = lineColor,
                                                fontFamily = JetBrainsMono,
                                                fontSize = 11.5.sp,
                                                lineHeight = 16.sp,
                                                softWrap = false
                                            )
                                        }
                                    }
                                }
                                Box(Modifier.fillMaxWidth().height(1.dp).background(tokens.border))
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun GitSheetDialog(
    status: GitStatusData?,
    pushPreview: GitPushPreviewData?,
    busy: Boolean,
    banner: String,
    error: String,
    screen: String,
    isOnline: Boolean,
    tokens: CockpitTokens,
    onDismiss: () -> Unit,
    onScreenChange: (String) -> Unit,
    onRefresh: () -> Unit,
    onCommit: (String, String) -> Unit,
    onOpenPushPreview: () -> Unit,
    onPush: (String) -> Unit
) {
    var commitMessage by remember { mutableStateOf("") }
    // Explicit colours: the Material defaults drew typed text and disabled buttons near-invisible on the dark
    // cockpit (live check 11/30). Same tokens as the composer and its Send button.
    val gitButtonPadding = PaddingValues(horizontal = 8.dp, vertical = 8.dp)
    val gitFilledColors = ButtonDefaults.buttonColors(
        containerColor = tokens.button, contentColor = tokens.buttonText,
        disabledContainerColor = tokens.button.copy(alpha = 0.38f),
        disabledContentColor = tokens.buttonText.copy(alpha = 0.55f)
    )
    val gitOutlinedColors = ButtonDefaults.outlinedButtonColors(
        contentColor = tokens.text,
        disabledContentColor = tokens.faint
    )
    val gitButtonText: @Composable (String) -> Unit = { label ->
        Text(label, maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis)
    }

    Dialog(onDismissRequest = onDismiss) {
        Surface(
            shape = RoundedCornerShape(14.dp),
            color = tokens.surface,
            modifier = Modifier
                .fillMaxWidth()
                .border(1.dp, tokens.border, RoundedCornerShape(14.dp))
        ) {
            Column(
                modifier = Modifier.padding(14.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        when (screen) {
                            "commit" -> "Git · Commit"
                            "push" -> "Git · Push"
                            else -> "Git"
                        },
                        color = tokens.text,
                        fontWeight = FontWeight.Bold,
                        fontSize = 16.sp
                    )
                    TextButton(onClick = onDismiss) { Text("Close", color = tokens.dim) }
                }

                if (!isOnline) {
                    Text("PC offline", color = tokens.danger, fontSize = 12.sp)
                }
                if (banner.isNotEmpty()) {
                    Text(banner, color = tokens.ok, fontSize = 12.sp)
                }
                if (error.isNotEmpty()) {
                    Text(error, color = tokens.danger, fontSize = 12.sp)
                }

                when (screen) {
                    "commit" -> {
                        val st = status
                        val totalCount = if (st != null) WorkspaceEngine.gitTotalFileCount(st) else 0
                        Text(
                            WorkspaceEngine.gitFilesToCommitLine(totalCount),
                            color = tokens.dim,
                            fontSize = 12.sp
                        )
                        if (st != null) {
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .heightIn(max = 160.dp)
                                    .verticalScroll(rememberScrollState()),
                                verticalArrangement = Arrangement.spacedBy(4.dp)
                            ) {
                                st.files.forEach { f ->
                                    Text(
                                        "${WorkspaceEngine.gitStatusLetter(f.status)}  ${f.path}",
                                        color = tokens.text,
                                        fontFamily = JetBrainsMono,
                                        fontSize = 11.sp
                                    )
                                }
                                if (st.moreFiles > 0) {
                                    Text("+${st.moreFiles} more", color = tokens.faint, fontSize = 11.sp)
                                }
                            }
                        }
                        OutlinedTextField(
                            value = commitMessage,
                            onValueChange = { commitMessage = it },
                            label = { Text("Commit message") },
                            modifier = Modifier.fillMaxWidth(),
                            minLines = 2,
                            maxLines = 4,
                            colors = OutlinedTextFieldDefaults.colors(
                                focusedTextColor = tokens.text, unfocusedTextColor = tokens.text,
                                focusedLabelColor = tokens.text, unfocusedLabelColor = tokens.dim,
                                focusedBorderColor = tokens.text, unfocusedBorderColor = tokens.border,
                                cursorColor = tokens.text
                            )
                        )
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp)
                        ) {
                            OutlinedButton(
                                onClick = { onScreenChange("status") },
                                enabled = !busy,
                                colors = gitOutlinedColors,
                                contentPadding = gitButtonPadding,
                                modifier = Modifier.weight(1f)
                            ) { gitButtonText("Back") }
                            Button(
                                onClick = {
                                    val tok = status?.token ?: ""
                                    onCommit(commitMessage, tok)
                                },
                                enabled = isOnline && !busy && WorkspaceEngine.canSubmitGitCommit(status, commitMessage),
                                colors = gitFilledColors,
                                contentPadding = gitButtonPadding,
                                modifier = Modifier.weight(1.4f)
                            ) {
                                gitButtonText(WorkspaceEngine.gitCommitButtonLabel(totalCount, busy))
                            }
                        }
                    }

                    "push" -> {
                        val prev = pushPreview
                        if (prev == null) {
                            Text("Loading push preview...", color = tokens.dim, fontSize = 12.sp)
                        } else {
                            Text(
                                "${prev.branch} \u2192 ${prev.remote}",
                                color = tokens.dim,
                                fontSize = 12.sp
                            )
                            Surface(
                                shape = RoundedCornerShape(8.dp),
                                color = tokens.surface2,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .border(1.dp, tokens.border, RoundedCornerShape(8.dp))
                            ) {
                                Text(
                                    prev.commandText,
                                    color = tokens.text,
                                    fontFamily = JetBrainsMono,
                                    fontSize = 11.5.sp,
                                    modifier = Modifier.padding(8.dp)
                                )
                            }
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .heightIn(max = 180.dp)
                                    .verticalScroll(rememberScrollState()),
                                verticalArrangement = Arrangement.spacedBy(4.dp)
                            ) {
                                prev.commits.forEach { c ->
                                    Text(
                                        "${c.short}  ${c.subject}",
                                        color = tokens.text,
                                        fontFamily = JetBrainsMono,
                                        fontSize = 11.sp
                                    )
                                }
                                if (prev.moreCommits > 0) {
                                    Text("+${prev.moreCommits} more", color = tokens.faint, fontSize = 11.sp)
                                }
                            }
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(8.dp)
                            ) {
                                OutlinedButton(
                                    onClick = { onScreenChange("status") },
                                    enabled = !busy,
                                    colors = gitOutlinedColors,
                                    contentPadding = gitButtonPadding,
                                    modifier = Modifier.weight(1f)
                                ) { gitButtonText("Cancel") }
                                Button(
                                    onClick = { onPush(prev.token) },
                                    enabled = isOnline && !busy,
                                    colors = gitFilledColors,
                                    contentPadding = gitButtonPadding,
                                    modifier = Modifier.weight(1f)
                                ) { gitButtonText(if (busy) "Pushing..." else "Push") }
                            }
                        }
                    }

                    else -> {
                        val st = status
                        if (st == null) {
                            Text(
                                if (busy) "Checking repository status..." else "Tap Refresh to load git status.",
                                color = tokens.dim,
                                fontSize = 12.sp
                            )
                        } else {
                            Text(
                                WorkspaceEngine.gitBranchSummary(st),
                                color = tokens.text,
                                fontFamily = JetBrainsMono,
                                fontSize = 11.5.sp
                            )
                            val busyLine = WorkspaceEngine.gitBusyLine(st.busyAgents)
                            if (busyLine != null) {
                                Text(busyLine, color = tokens.danger, fontSize = 11.5.sp)
                            }
                            if (st.clean) {
                                Text("Working tree is clean.", color = tokens.dim, fontSize = 12.sp)
                            } else {
                                Column(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .heightIn(max = 200.dp)
                                        .verticalScroll(rememberScrollState()),
                                    verticalArrangement = Arrangement.spacedBy(4.dp)
                                ) {
                                    st.files.forEach { f ->
                                        Text(
                                            "${WorkspaceEngine.gitStatusLetter(f.status)}  ${f.path}",
                                            color = tokens.text,
                                            fontFamily = JetBrainsMono,
                                            fontSize = 11.sp
                                        )
                                    }
                                    if (st.moreFiles > 0) {
                                        Text("+${st.moreFiles} more", color = tokens.faint, fontSize = 11.sp)
                                    }
                                }
                            }
                        }
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp)
                        ) {
                            OutlinedButton(
                                onClick = onRefresh,
                                enabled = isOnline && !busy,
                                colors = gitOutlinedColors,
                                contentPadding = gitButtonPadding,
                                modifier = Modifier.weight(1f)
                            ) { gitButtonText("Refresh") }
                            OutlinedButton(
                                onClick = {
                                    commitMessage = ""
                                    onScreenChange("commit")
                                },
                                enabled = isOnline && !busy && status != null && !status.clean,
                                colors = gitOutlinedColors,
                                contentPadding = gitButtonPadding,
                                modifier = Modifier.weight(1f)
                            ) { gitButtonText("Commit\u2026") }
                            Button(
                                onClick = onOpenPushPreview,
                                enabled = isOnline && !busy && status != null,
                                colors = gitFilledColors,
                                contentPadding = gitButtonPadding,
                                modifier = Modifier.weight(1f)
                            ) { gitButtonText("Push\u2026") }
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun SessionsSheetDialog(
    sessions: List<AgentSessionData>,
    agents: Map<String, AgentSpec>,
    isDaylight: Boolean,
    tokens: CockpitTokens,
    onDismiss: () -> Unit,
    onTapSession: (String) -> Unit,
    onRenameSession: (String, String) -> Unit
) {
    var renaming by remember { mutableStateOf<AgentSessionData?>(null) }
    var renameDraft by remember { mutableStateOf("") }
    var renameError by remember { mutableStateOf("") }
    val nowSec = System.currentTimeMillis() / 1000L

    val targetRename = renaming
    if (targetRename != null) {
        AlertDialog(
            onDismissRequest = { renaming = null; renameError = "" },
            title = { Text("Rename session", color = tokens.text, fontWeight = FontWeight.Bold, fontSize = 15.sp) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    OutlinedTextField(
                        value = renameDraft,
                        onValueChange = { renameDraft = it; renameError = "" },
                        singleLine = true,
                        label = { Text("Name (1-40 chars)") }
                    )
                    if (renameError.isNotEmpty()) {
                        Text(renameError, color = tokens.danger, fontSize = 11.5.sp)
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    val valid = WorkspaceEngine.validateSessionName(renameDraft)
                    if (valid == null) {
                        renameError = "Use 1-40 characters on a single line."
                    } else {
                        onRenameSession(targetRename.agent, valid)
                        renaming = null
                        renameError = ""
                    }
                }) { Text("Save") }
            },
            dismissButton = {
                TextButton(onClick = { renaming = null; renameError = "" }) { Text("Cancel") }
            },
            containerColor = tokens.surface2,
            textContentColor = tokens.text
        )
    }

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false)
    ) {
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(Color.Black.copy(alpha = 0.5f))
                .clickable(onClick = onDismiss),
            contentAlignment = Alignment.BottomCenter
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(topStart = 16.dp, topEnd = 16.dp))
                    .background(tokens.surface2)
                    .border(1.dp, tokens.border, RoundedCornerShape(topStart = 16.dp, topEnd = 16.dp))
                    .clickable(enabled = false, onClick = {})
                    .navigationBarsPadding()
                    .padding(horizontal = 14.dp, vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("Sessions", color = tokens.text, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                        Text("Tap to filter & target · Long-press to rename", color = tokens.dim, fontSize = 11.sp)
                    }
                    TextButton(onClick = onDismiss) {
                        Text("Close", color = tokens.text, fontWeight = FontWeight.Bold)
                    }
                }
                Box(Modifier.fillMaxWidth().height(1.dp).background(tokens.border))
                if (sessions.isEmpty()) {
                    Text(
                        "Loading sessions...",
                        color = tokens.dim,
                        fontSize = 12.5.sp,
                        modifier = Modifier.padding(vertical = 12.dp)
                    )
                } else {
                    sessions.forEach { entry ->
                        val spec = agents[entry.agent]
                        val colourHex = if (isDaylight) spec?.daylightColour else spec?.darkColour
                        val agentColour = colourHex?.let(::parseHexColor) ?: tokens.text
                        val badge = spec?.badge ?: entry.agent.uppercase(Locale.US)
                        val stateWord = WorkspaceEngine.sessionStateWord(entry.state)
                        val dotColour = when (stateWord) {
                            "working" -> agentColour
                            "ready" -> tokens.ok
                            "idle" -> Color(0xFFE0962F)
                            else -> tokens.faint
                        }
                        val lastActive = WorkspaceEngine.formatLastActive(entry.lastTs, nowSec)
                        val usageLine = WorkspaceEngine.formatUsageLine(entry.usage)

                        Column(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(10.dp))
                                .background(tokens.surface)
                                .border(1.dp, tokens.border, RoundedCornerShape(10.dp))
                                .combinedClickable(
                                    onClick = { onTapSession(entry.agent) },
                                    onLongClick = {
                                        renaming = entry
                                        renameDraft = entry.name
                                        renameError = ""
                                    }
                                )
                                .padding(horizontal = 12.dp, vertical = 10.dp),
                            verticalArrangement = Arrangement.spacedBy(4.dp)
                        ) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp)
                            ) {
                                AgentBadge(badge, agentColour)
                                Text(
                                    entry.name,
                                    color = tokens.text,
                                    fontWeight = FontWeight.Bold,
                                    fontSize = 14.sp,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f)
                                )
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                                    modifier = Modifier.semantics(mergeDescendants = true) {
                                        contentDescription = "State: $stateWord"
                                    }
                                ) {
                                    Box(Modifier.size(8.dp).clip(CircleShape).background(dotColour))
                                    Text(
                                        stateWord,
                                        color = tokens.dim,
                                        fontFamily = JetBrainsMono,
                                        fontSize = 11.sp
                                    )
                                }
                            }
                            Text(
                                lastActive,
                                color = tokens.faint,
                                fontSize = 11.5.sp
                            )
                            Text(
                                usageLine,
                                color = tokens.dim,
                                fontFamily = JetBrainsMono,
                                fontSize = 11.5.sp
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun MoreWithOhmCard(
    hint: Hint,
    tokens: CockpitTokens,
    onSeeHow: () -> Unit,
    onDismissForever: () -> Unit
) {
    val shape = RoundedCornerShape(8.dp)
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(top = 6.dp)
            .clip(shape)
            .background(tokens.surface2)
            .border(1.dp, tokens.border, shape)
            .padding(horizontal = 10.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp)
    ) {
        Text(hint.title, color = tokens.text, fontWeight = FontWeight.Bold, fontSize = 12.5.sp)
        Text(hint.body, color = tokens.dim, fontSize = 11.5.sp, lineHeight = 16.sp)
        Row(
            modifier = Modifier.padding(top = 2.dp),
            horizontalArrangement = Arrangement.spacedBy(12.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                "See how",
                color = tokens.text,
                fontWeight = FontWeight.Bold,
                fontSize = 12.sp,
                textDecoration = TextDecoration.Underline,
                modifier = Modifier.clickable(onClick = onSeeHow).padding(vertical = 2.dp)
            )
            Text(
                "Don't show again",
                color = tokens.faint,
                fontSize = 11.5.sp,
                modifier = Modifier.clickable(onClick = onDismissForever).padding(vertical = 2.dp)
            )
        }
    }
}

@Composable
private fun MoreWithOhmMenuDialog(
    tokens: CockpitTokens,
    onDismiss: () -> Unit,
    onOpenUrl: (String) -> Unit
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("More with Ohm", color = tokens.text, fontWeight = FontWeight.Bold, fontSize = 16.sp) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                MoreWithOhm.menuRows().forEach { row ->
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(8.dp))
                            .background(tokens.surface)
                            .border(1.dp, tokens.border, RoundedCornerShape(8.dp))
                            .clickable { onOpenUrl(row.url) }
                            .padding(horizontal = 10.dp, vertical = 8.dp),
                        verticalArrangement = Arrangement.spacedBy(3.dp)
                    ) {
                        Text(row.title, color = tokens.text, fontWeight = FontWeight.Bold, fontSize = 13.sp)
                        Text(row.body, color = tokens.dim, fontSize = 11.5.sp, lineHeight = 16.sp)
                        Text(
                            "See how",
                            color = tokens.text,
                            fontWeight = FontWeight.SemiBold,
                            fontSize = 11.5.sp,
                            textDecoration = TextDecoration.Underline,
                            modifier = Modifier.padding(top = 2.dp)
                        )
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
        containerColor = tokens.surface2,
        textContentColor = tokens.text
    )
}

@Composable
private fun HeaderIconButton(glyph: String, tokens: CockpitTokens, enabled: Boolean = true, onClick: () -> Unit) {
    Box(
        modifier = Modifier.size(30.dp).clip(RoundedCornerShape(8.dp)).background(tokens.surface)
            .border(1.dp, tokens.border, RoundedCornerShape(8.dp)).clickable(enabled = enabled, onClick = onClick),
        contentAlignment = Alignment.Center
    ) {
        Text(glyph, color = if (enabled) tokens.dim else tokens.faint, fontSize = 14.sp, maxLines = 1)
    }
}

@Composable
fun CockpitScreen(
    state: CockpitUiState,
    sessions: List<AgentSessionData>,
    draft: String,
    secondPcHint: Hint?,
    hintShown: Set<Moment>,
    hintDismissed: Set<Moment>,
    onMarkHintShown: (Moment) -> Unit,
    onDismissHint: (Moment) -> Unit,
    onOpenHintUrl: (String) -> Unit,
    onRefreshSessions: () -> Unit,
    gitStatus: GitStatusData?,
    gitPushPreview: GitPushPreviewData?,
    gitBusy: Boolean,
    gitBanner: String,
    gitError: String,
    gitScreen: String,
    onGitScreenChange: (String) -> Unit,
    onRefreshGit: () -> Unit,
    onCommitGit: (String, String) -> Unit,
    onOpenPushPreview: () -> Unit,
    onPushGit: (String) -> Unit,
    onSelectSession: (String) -> Unit,
    onRenameSession: (String, String) -> Unit,
    onDraftChange: (String) -> Unit,
    onToggleTheme: () -> Unit,
    onClear: () -> Unit,
    onSelectAll: () -> Unit,
    onTapSpineAgent: (String) -> Unit,
    onTapMessage: (WorkspaceMessage) -> Unit,
    onQuoteHunk: (WorkspaceMessage, DiffFileData, DiffHunkData) -> Unit,
    onClearTarget: () -> Unit,
    onSend: () -> Unit,
    onDecideCard: (String, Boolean) -> Unit,
    onVoiceToggle: () -> Unit,
    onQuickRun: () -> Unit,
    onApproveNext: () -> Unit,
    onRetryConnection: () -> Unit,
    onUnpair: () -> Unit
) {
    val tokens = cockpitTokens(state.isDaylight)
    fun agentColor(id: String): Color {
        val spec = state.agents[id] ?: return tokens.text
        return parseHexColor(if (state.isDaylight) spec.daylightColour else spec.darkColour)
    }
    var showClearConfirm by remember { mutableStateOf(false) }
    var showHeaderMenu by remember { mutableStateOf(false) }
    var showUnpairConfirm by remember { mutableStateOf(false) }
    var showSessionsSheet by remember { mutableStateOf(false) }
    var showGitSheet by remember { mutableStateOf(false) }
    var showMoreWithOhmMenu by remember { mutableStateOf(false) }
    var alwaysOnHint by remember { mutableStateOf<Hint?>(null) }
    var visualHintMsgId by remember { mutableStateOf<String?>(null) }
    var visualHint by remember { mutableStateOf<Hint?>(null) }
    var diffMessage by remember { mutableStateOf<WorkspaceMessage?>(null) }

    LaunchedEffect(state.messages, hintShown, hintDismissed) {
        if (visualHintMsgId == null) {
            val match = state.messages.firstOrNull { msg ->
                val diff = msg.diff
                diff != null && MoreWithOhm.touchesVisualFiles(diff.files.map { it.path })
            }
            if (match != null) {
                val hint = MoreWithOhm.hintFor(Moment.VISUAL_FILES, hintShown, hintDismissed)
                if (hint != null) {
                    onMarkHintShown(Moment.VISUAL_FILES)
                    visualHintMsgId = match.id
                    visualHint = hint
                }
            }
        }
    }

    if (showMoreWithOhmMenu) {
        MoreWithOhmMenuDialog(
            tokens = tokens,
            onDismiss = { showMoreWithOhmMenu = false },
            onOpenUrl = onOpenHintUrl
        )
    }
    val activeAlwaysOn = alwaysOnHint
    if (activeAlwaysOn != null) {
        AlertDialog(
            onDismissRequest = { alwaysOnHint = null },
            title = { Text(activeAlwaysOn.title, color = tokens.text, fontWeight = FontWeight.Bold, fontSize = 15.sp) },
            text = { Text(activeAlwaysOn.body, color = tokens.dim, fontSize = 12.5.sp) },
            confirmButton = {
                TextButton(onClick = {
                    alwaysOnHint = null
                    onOpenHintUrl(activeAlwaysOn.url)
                }) { Text("See how") }
            },
            dismissButton = {
                TextButton(onClick = {
                    alwaysOnHint = null
                    onDismissHint(Moment.ALWAYS_ON)
                }) { Text("Don't show again") }
            },
            containerColor = tokens.surface2,
            textContentColor = tokens.text
        )
    }
    if (showSessionsSheet) {
        SessionsSheetDialog(
            sessions = sessions,
            agents = state.agents,
            isDaylight = state.isDaylight,
            tokens = tokens,
            onDismiss = { showSessionsSheet = false },
            onTapSession = { agentId ->
                showSessionsSheet = false
                onSelectSession(agentId)
            },
            onRenameSession = onRenameSession
        )
    }

    if (showGitSheet) {
        GitSheetDialog(
            status = gitStatus,
            pushPreview = gitPushPreview,
            busy = gitBusy,
            banner = gitBanner,
            error = gitError,
            screen = gitScreen,
            isOnline = state.isOnline,
            tokens = tokens,
            onDismiss = { showGitSheet = false },
            onScreenChange = onGitScreenChange,
            onRefresh = onRefreshGit,
            onCommit = onCommitGit,
            onOpenPushPreview = onOpenPushPreview,
            onPush = onPushGit
        )
    }
    val activeDiffMsg = diffMessage
    val activeDiff = activeDiffMsg?.diff
    if (activeDiffMsg != null && activeDiff != null) {
        DiffViewerDialog(
            message = activeDiffMsg,
            diff = activeDiff,
            tokens = tokens,
            onDismiss = { diffMessage = null },
            onTapHunk = { file, hunk ->
                diffMessage = null
                onQuoteHunk(activeDiffMsg, file, hunk)
            }
        )
    }
    val openQuestionIds = WorkspaceEngine.waitingQueue(state).map { it.id }.toSet()
    val clearCount = state.messages.count { msg ->
        msg.id !in openQuestionIds && !(msg.kind == "approval_card" &&
            (msg.card?.resolution == null || msg.card?.resolution == "approved"))
    }
    if (showClearConfirm) {
        AlertDialog(
            onDismissRequest = { showClearConfirm = false },
            text = { Text("Clear $clearCount old messages? Pending approvals and open questions stay.") },
            confirmButton = { TextButton(onClick = { showClearConfirm = false; onClear() }) { Text("Clear") } },
            dismissButton = { TextButton(onClick = { showClearConfirm = false }) { Text("Cancel") } },
            containerColor = tokens.surface2, textContentColor = tokens.text
        )
    }
    if (showUnpairConfirm) {
        AlertDialog(
            onDismissRequest = { showUnpairConfirm = false },
            text = { Text("Unpair this phone? Your PC will forget it, and you'll need a new code to pair again.") },
            confirmButton = { TextButton(onClick = { showUnpairConfirm = false; onUnpair() }) { Text("Unpair") } },
            dismissButton = { TextButton(onClick = { showUnpairConfirm = false }) { Text("Cancel") } },
            containerColor = tokens.surface2, textContentColor = tokens.text
        )
    }

    Column(
        modifier = Modifier.fillMaxSize().background(tokens.surface)
            .statusBarsPadding().navigationBarsPadding().imePadding()
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().background(tokens.surface).padding(horizontal = 14.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(5.dp)
        ) {
            Row(modifier = Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically) {
                Text("Ohm1", color = tokens.text, fontWeight = FontWeight.Bold, fontSize = 17.sp)
                Text(" · Cockpit", color = tokens.faint, fontWeight = FontWeight.SemiBold, fontSize = 17.sp)
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                modifier = Modifier.clip(CircleShape).background(tokens.surface2).padding(horizontal = 6.dp, vertical = 4.dp)
            ) {
                Box(Modifier.size(7.dp).clip(CircleShape).background(if (state.isOnline) tokens.ok else tokens.faint))
                Text(
                    if (state.isOnline) "Live" else "Offline", color = tokens.dim,
                    fontFamily = JetBrainsMono, fontWeight = FontWeight.SemiBold, fontSize = 11.sp
                )
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier
                    .clip(RoundedCornerShape(8.dp))
                    .background(tokens.surface2)
                    .border(1.dp, tokens.border, RoundedCornerShape(8.dp))
                    .clickable(enabled = state.isOnline) {
                        onRefreshSessions()
                        showSessionsSheet = true
                    }
                    .padding(horizontal = 8.dp, vertical = 5.dp)
            ) {
                Text(
                    "Sessions",
                    color = if (state.isOnline) tokens.text else tokens.faint,
                    fontWeight = FontWeight.SemiBold,
                    fontSize = 11.5.sp
                )
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier
                    .clip(RoundedCornerShape(8.dp))
                    .background(tokens.surface2)
                    .border(1.dp, tokens.border, RoundedCornerShape(8.dp))
                    .clickable(enabled = state.isOnline) {
                        onGitScreenChange("status")
                        onRefreshGit()
                        showGitSheet = true
                    }
                    .padding(horizontal = 8.dp, vertical = 5.dp)
            ) {
                Text(
                    "Git",
                    color = if (state.isOnline) tokens.text else tokens.faint,
                    fontWeight = FontWeight.SemiBold,
                    fontSize = 11.5.sp
                )
            }
            HeaderIconButton("⌫", tokens, enabled = state.isOnline) { showClearConfirm = true }
            HeaderIconButton(if (state.isDaylight) "☾" else "☀", tokens, onClick = onToggleTheme)
            Box {
                HeaderIconButton("⋯", tokens) { showHeaderMenu = true }
                DropdownMenu(
                    expanded = showHeaderMenu, onDismissRequest = { showHeaderMenu = false },
                    modifier = Modifier.background(tokens.surface2)
                ) {
                    DropdownMenuItem(
                        text = { Text("Always-on companion", color = tokens.text) },
                        onClick = {
                            showHeaderMenu = false
                            val hint = MoreWithOhm.hintFor(Moment.ALWAYS_ON, hintShown, hintDismissed)
                            if (hint != null) {
                                onMarkHintShown(Moment.ALWAYS_ON)
                                alwaysOnHint = hint
                            } else {
                                showMoreWithOhmMenu = true
                            }
                        }
                    )
                    DropdownMenuItem(
                        text = { Text("More with Ohm", color = tokens.text) },
                        onClick = { showHeaderMenu = false; showMoreWithOhmMenu = true }
                    )
                    DropdownMenuItem(
                        text = { Text("Unpair this phone", color = tokens.text) },
                        onClick = { showHeaderMenu = false; showUnpairConfirm = true }
                    )
                }
            }
        }
        Box(Modifier.fillMaxWidth().height(1.dp).background(tokens.border))

        Row(modifier = Modifier.weight(1f).fillMaxWidth()) {
            Column(
                modifier = Modifier.width(46.dp).fillMaxHeight().background(tokens.surface)
                    .drawBehind {
                        drawRect(
                            tokens.border,
                            topLeft = androidx.compose.ui.geometry.Offset(size.width - 1.dp.toPx(), 0f),
                            size = androidx.compose.ui.geometry.Size(1.dp.toPx(), size.height)
                        )
                    }
                    .padding(horizontal = 5.dp, vertical = 10.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                val allSelected = state.filterAgent == null && state.targetAgent == null
                Box(modifier = Modifier.size(36.dp), contentAlignment = Alignment.Center) {
                    Box(
                        modifier = Modifier.size(34.dp).clip(CircleShape).background(tokens.surface2)
                            .border(
                                if (allSelected) 2.dp else 1.dp,
                                if (allSelected) tokens.text else tokens.border, CircleShape
                            )
                            .clickable(onClick = onSelectAll), contentAlignment = Alignment.Center
                    ) {
                        Text("ALL", color = tokens.text, fontFamily = JetBrainsMono, fontWeight = FontWeight.Bold, fontSize = 9.sp)
                    }
                }
                val queueAgents = WorkspaceEngine.waitingQueue(state).map { it.agent }.toSet()
                state.agents.values.forEach { spec ->
                    val colour = agentColor(spec.id)
                    val selected = state.targetAgent == spec.id
                    val asking = spec.state == AgentRunState.ASKING || spec.id in queueAgents
                    Box(modifier = Modifier.size(36.dp), contentAlignment = Alignment.Center) {
                        Box(
                            modifier = Modifier.size(34.dp).clip(CircleShape).background(tokens.surface2)
                                .border(if (selected) 2.dp else 1.dp, if (selected) colour else tokens.border, CircleShape)
                                .clickable { onTapSpineAgent(spec.id) }, contentAlignment = Alignment.Center
                        ) {
                            Text(spec.badge, color = colour, fontFamily = JetBrainsMono, fontWeight = FontWeight.Bold, fontSize = 9.sp)
                        }
                        if (asking) Box(Modifier.align(Alignment.TopEnd).size(6.dp).clip(CircleShape).background(colour))
                    }
                }
            }
            if (!state.isOnline) {
                Column(
                    modifier = Modifier.weight(1f).fillMaxHeight().padding(20.dp),
                    verticalArrangement = Arrangement.Center,
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    Text(state.statusText, color = tokens.danger, fontWeight = FontWeight.Bold, fontSize = 18.sp)
                    Spacer(Modifier.height(6.dp))
                    Text(state.offlineHint, color = tokens.dim, fontSize = 12.sp, textAlign = TextAlign.Center)
                    Spacer(Modifier.height(14.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        Button(
                            onClick = onRetryConnection,
                            colors = ButtonDefaults.buttonColors(containerColor = tokens.button, contentColor = tokens.buttonText)
                        ) { Text("Retry", fontWeight = FontWeight.Bold) }
                        OutlinedButton(onClick = onUnpair, border = BorderStroke(1.dp, tokens.border)) {
                            Text("Re-pair", color = tokens.text)
                        }
                    }
                }
            } else {
                val visibleMessages = WorkspaceEngine.collapseAutoRuns(
                    WorkspaceEngine.filterMessagesForAgent(state.messages, state.filterAgent)
                )
                val listState = rememberLazyListState()
                val lastId = visibleMessages.lastOrNull()?.id
                LaunchedEffect(lastId, visibleMessages.size) {
                    if (visibleMessages.isNotEmpty()) listState.animateScrollToItem(visibleMessages.size - 1)
                }
                Column(modifier = Modifier.weight(1f).fillMaxHeight()) {
                if (state.filterAgent != null) {
                    val filterLabel = state.agents[state.filterAgent]?.label ?: state.filterAgent
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(tokens.surface2)
                            .padding(horizontal = 12.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        Text(
                            "Showing $filterLabel",
                            color = tokens.dim,
                            fontSize = 12.sp,
                            modifier = Modifier.weight(1f)
                        )
                        Text(
                            "All agents",
                            color = tokens.text,
                            fontWeight = FontWeight.Bold,
                            fontSize = 11.5.sp,
                            modifier = Modifier
                                .clip(RoundedCornerShape(6.dp))
                                .background(tokens.surface3)
                                .border(1.dp, tokens.border, RoundedCornerShape(6.dp))
                                .clickable(onClick = onSelectAll)
                                .padding(horizontal = 8.dp, vertical = 3.dp)
                        )
                    }
                    Box(Modifier.fillMaxWidth().height(1.dp).background(tokens.border))
                }
                if (secondPcHint != null) {
                    Box(modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp)) {
                        MoreWithOhmCard(
                            hint = secondPcHint,
                            tokens = tokens,
                            onSeeHow = { onOpenHintUrl(secondPcHint.url) },
                            onDismissForever = { onDismissHint(Moment.SECOND_PC) }
                        )
                    }
                }
                LazyColumn(
                    state = listState,
                    modifier = Modifier.weight(1f).fillMaxWidth().padding(horizontal = 12.dp),
                    contentPadding = PaddingValues(top = 12.dp, bottom = 6.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    if (visibleMessages.isEmpty()) {
                        item(key = "empty") {
                            // An empty thread was a blank rectangle (Fold check): say what to do next.
                            Column(modifier = Modifier.fillMaxWidth().padding(top = 48.dp, start = 8.dp, end = 8.dp)) {
                                Text("No messages yet", color = tokens.text, fontWeight = FontWeight.Bold, fontSize = 15.sp)
                                Spacer(Modifier.height(6.dp))
                                Text(
                                    if (state.filterAgent == null) "Tap an agent on the left, then send it a task."
                                    else "Nothing from this agent yet. Tap ALL to see everything.",
                                    color = tokens.dim, fontSize = 13.sp
                                )
                            }
                        }
                    }
                    items(visibleMessages, key = { it.id }) { message ->
                        val colour = if (message.agent == "person") tokens.text else agentColor(message.agent)
                        val spec = state.agents[message.agent]
                        val badge = spec?.badge ?: "YOU"
                        val label = WorkspaceEngine.messageHeaderLabel(message, state.agents)
                        val card = message.card
                        if (card != null && card.auto) {
                            AutoRunRow(message, colour, tokens)
                        } else if (card != null) {
                            ApprovalMessage(
                                message, card, badge, label, colour, tokens,
                                onTap = { onTapMessage(message) },
                                onDecide = { approved -> onDecideCard(message.id, approved) }
                            )
                        } else {
                            Column(
                                modifier = Modifier.fillMaxWidth().clickable { onTapMessage(message) }
                                    .drawBehind { drawRect(colour, size = size.copy(width = 2.dp.toPx())) }
                                    .padding(start = 10.dp, top = 4.dp, bottom = 4.dp)
                            ) {
                                val result = message.result
                                when {
                                    message.kind == "result" && result?.type == "command" -> {
                                        CommandResult(result, colour, tokens, message.id)
                                    }
                                    message.kind == "result" && result?.type == "files" -> FileResults(result.files, tokens)
                                    else -> {
                                        MessageHeader(badge, label, message.kind, message.ts, colour, tokens)
                                        if (message.text.isNotBlank()) AgentMarkdown(message.text, tokens)
                                        if (message.kind == "plan" && message.plan.isNotEmpty()) {
                                            Spacer(Modifier.height(4.dp))
                                            PlanChecklist(message.plan, colour, tokens)
                                        }
                                    }
                                }
                                message.diff?.let { diff ->
                                    DiffChip(diff, tokens) { diffMessage = message }
                                    val vHint = visualHint
                                    if (visualHintMsgId == message.id && vHint != null) {
                                        MoreWithOhmCard(
                                            hint = vHint,
                                            tokens = tokens,
                                            onSeeHow = { onOpenHintUrl(vHint.url) },
                                            onDismissForever = {
                                                visualHint = null
                                                visualHintMsgId = null
                                                onDismissHint(Moment.VISUAL_FILES)
                                            }
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
                }
            }
        }

        val targetSpec = state.targetAgent?.let { state.agents[it] }
        val targetColour = targetSpec?.let { agentColor(it.id) }
        Column(
            modifier = Modifier.fillMaxWidth().background(tokens.surface)
                .drawBehind { drawRect(tokens.border, size = androidx.compose.ui.geometry.Size(size.width, 1.dp.toPx())) }
                .padding(horizontal = 12.dp, vertical = 10.dp)
        ) {
            Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                if (targetSpec != null && targetColour != null) {
                    Row(
                        modifier = Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        Text("To:", color = tokens.dim, fontSize = 12.sp)
                        AgentBadge(targetSpec.badge, targetColour)
                        Text(targetSpec.label, color = targetColour, fontWeight = FontWeight.Bold, fontSize = 12.sp)
                    }
                    Text(
                        "✕", color = tokens.faint, fontSize = 14.sp,
                        modifier = Modifier.clickable(onClick = onClearTarget).padding(4.dp)
                    )
                } else {
                    Text("Tap an agent to choose who gets this", color = tokens.dim, fontSize = 12.sp)
                }
            }
            Row(
                modifier = Modifier.fillMaxWidth().padding(top = 7.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Box(
                    modifier = Modifier.weight(1f).heightIn(min = 52.dp, max = 140.dp)
                        .border(1.5.dp, targetColour ?: tokens.border, RoundedCornerShape(10.dp))
                ) {
                OutlinedTextField(
                    value = draft,
                    onValueChange = onDraftChange,
                    placeholder = {
                        Text(
                            if (targetSpec != null) "Reply to ${targetSpec.label}…" else "Message an agent…",
                            fontSize = 13.5.sp, color = tokens.faint
                        )
                    },
                    singleLine = false,
                    maxLines = 5,
                    shape = RoundedCornerShape(10.dp),
                    textStyle = LocalTextStyle.current.copy(fontFamily = InterTight, fontSize = 13.5.sp),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                    keyboardActions = KeyboardActions(onSend = { onSend() }),
                    modifier = Modifier.fillMaxWidth(),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedTextColor = tokens.text, unfocusedTextColor = tokens.text,
                        focusedBorderColor = Color.Transparent,
                        unfocusedBorderColor = Color.Transparent,
                        focusedContainerColor = tokens.surface2, unfocusedContainerColor = tokens.surface2,
                        cursorColor = targetColour ?: tokens.text
                    )
                )
                }
                Button(
                    onClick = onSend, enabled = draft.isNotBlank(), shape = RoundedCornerShape(10.dp),
                    contentPadding = PaddingValues(horizontal = 16.dp),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = tokens.button, contentColor = tokens.buttonText,
                        disabledContainerColor = tokens.button.copy(alpha = 0.38f),
                        disabledContentColor = tokens.buttonText.copy(alpha = 0.55f)
                    ),
                    modifier = Modifier.height(48.dp)
                ) { Text("Send", fontWeight = FontWeight.Bold, fontSize = 13.5.sp) }
            }
            if (state.refusalHint.isNotEmpty()) {
                Text(
                    state.refusalHint, color = tokens.danger, fontSize = 11.sp, fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.padding(top = 5.dp)
                )
            }
        }
        Row(
            modifier = Modifier.fillMaxWidth().background(tokens.surface)
                .drawBehind { drawRect(tokens.border, size = androidx.compose.ui.geometry.Size(size.width, 1.dp.toPx())) }
                .padding(horizontal = 10.dp, vertical = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            OutlinedButton(
                onClick = onQuickRun, shape = RoundedCornerShape(8.dp), border = BorderStroke(1.dp, tokens.border),
                colors = ButtonDefaults.outlinedButtonColors(containerColor = tokens.surface, contentColor = tokens.text),
                modifier = Modifier.weight(1f)
            ) { Text("Quick Run", fontSize = 12.sp, fontWeight = FontWeight.Bold) }
            OutlinedButton(
                onClick = onApproveNext, shape = RoundedCornerShape(8.dp), border = BorderStroke(1.dp, tokens.border),
                colors = ButtonDefaults.outlinedButtonColors(containerColor = tokens.surface, contentColor = tokens.text),
                modifier = Modifier.weight(1f)
            ) { Text("Approve Next", fontSize = 12.sp, fontWeight = FontWeight.Bold) }
        }
    }
}
