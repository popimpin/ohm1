package com.ohm.alnoe

import org.json.JSONArray
import org.json.JSONObject
import java.net.URL
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.Base64
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocketFactory
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

class UnauthorizedException(message: String) : Exception(message)
class NotYourPcException : Exception("Not your PC")
class TlsPinMismatchException : CertificateException("Connection intercepted")

fun Throwable.tlsPinMismatch(): Boolean {
    var current: Throwable? = this
    while (current != null) {
        if (current is TlsPinMismatchException) return true
        current = current.cause
    }
    return false
}

data class PairClaimResult(
    val deviceId: String,
    val deviceKey: String,
    val serverId: String
)

private class PinnedTrustManager(tlsPin: String) : X509TrustManager {
    private val expectedPin = decodeHex(tlsPin)
    @Volatile var pinMatched: Boolean = false
        private set

    override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        throw CertificateException("Client certificates are not trusted")
    }

    override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        pinMatched = false
        val certificate = chain?.firstOrNull() ?: throw CertificateException("No server certificate")
        if (!matches(certificate)) throw TlsPinMismatchException()
        pinMatched = true
    }

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()

    fun matches(certificate: X509Certificate): Boolean =
        MessageDigest.isEqual(expectedPin, MessageDigest.getInstance("SHA-256").digest(certificate.encoded))
}

private fun decodeHex(hex: String): ByteArray {
    require(hex.matches(Regex("[0-9a-fA-F]{64}"))) { "Invalid TLS pin" }
    return ByteArray(hex.length / 2) { hex.substring(it * 2, it * 2 + 2).toInt(16).toByte() }
}

private fun ByteArray.hex(): String = joinToString("") { "%02x".format(it) }

private fun hmacSha256(key: ByteArray, message: ByteArray): ByteArray =
    Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(key, "HmacSHA256")) }.doFinal(message)

private fun signKey(deviceKey: String): ByteArray =
    hmacSha256(deviceKey.toByteArray(Charsets.UTF_8), "ohm1-sign-v1".toByteArray(Charsets.UTF_8))

private fun pinnedSocketFactory(tlsPin: String): Pair<SSLSocketFactory, PinnedTrustManager> {
    val trustManager = PinnedTrustManager(tlsPin)
    val context = SSLContext.getInstance("TLS")
    context.init(null, arrayOf<TrustManager>(trustManager), null)
    return context.socketFactory to trustManager
}

data class LiveStreamSnapshot(
    val seq: Int,
    val agents: Map<String, AgentSpec>,
    val messages: List<WorkspaceMessage>,
    val suggested: RouteSuggestion
)

object AlnoeClient {
    private fun requestJson(
        urlStr: String,
        method: String,
        tlsPin: String? = null,
        session: PairedSession? = null,
        body: JSONObject? = null,
        readTimeoutMs: Int = 20000
    ): Pair<Int, JSONObject> {
        val url = URL(urlStr)
        val pin = session?.tlsPin ?: tlsPin ?: throw IllegalArgumentException("TLS pin required")
        val (socketFactory, trustManager) = pinnedSocketFactory(pin)
        val bodyBytes = body?.toString()?.toByteArray(Charsets.UTF_8) ?: ByteArray(0)
        val timestamp = (System.currentTimeMillis() / 1000L).toString()
        val nonce = Base64.getUrlEncoder().withoutPadding().encodeToString(
            ByteArray(18).also { SecureRandom().nextBytes(it) }
        )
        val signingKey = session?.let { signKey(it.deviceKey) }
        val conn = (url.openConnection() as HttpsURLConnection).apply {
            requestMethod = method
            connectTimeout = 5000
            readTimeout = readTimeoutMs
            sslSocketFactory = socketFactory
            hostnameVerifier = HostnameVerifier { _, tlsSession ->
                trustManager.pinMatched && runCatching {
                    val certificate = tlsSession.peerCertificates.firstOrNull() as? X509Certificate
                    certificate != null && trustManager.matches(certificate)
                }.getOrDefault(false)
            }
            setRequestProperty("Accept", "application/json")
            if (session != null && signingKey != null) {
                val bodyHash = MessageDigest.getInstance("SHA-256").digest(bodyBytes).hex()
                val message = "$method\n${url.file}\n$timestamp\n$nonce\n$bodyHash".toByteArray(Charsets.UTF_8)
                setRequestProperty("X-Ohm-Device", session.deviceId)
                setRequestProperty("X-Ohm-Ts", timestamp)
                setRequestProperty("X-Ohm-Nonce", nonce)
                setRequestProperty("X-Ohm-Sig", hmacSha256(signingKey, message).hex())
            }
            if (body != null) {
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
            }
        }
        try {
            if (body != null) {
                conn.outputStream.use { it.write(bodyBytes) }
            }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val responseBytes = stream?.readBytes() ?: ByteArray(0)
            if (session != null && signingKey != null && code in 200..299) {
                val bodyHash = MessageDigest.getInstance("SHA-256").digest(responseBytes).hex()
                val message = "$nonce\n$code\n$bodyHash".toByteArray(Charsets.UTF_8)
                val expected = hmacSha256(signingKey, message).hex()
                val actual = conn.getHeaderField("X-Ohm-Resp-Sig")
                if (actual == null || !actual.matches(Regex("[0-9a-f]{64}")) ||
                    !MessageDigest.isEqual(expected.toByteArray(Charsets.US_ASCII), actual.toByteArray(Charsets.US_ASCII))
                ) {
                    throw NotYourPcException()
                }
            }
            val text = responseBytes.toString(Charsets.UTF_8).ifEmpty { "{}" }
            val parsed = runCatching { JSONObject(text) }.getOrElse { JSONObject() }
            return code to parsed
        } catch (error: Exception) {
            var cause: Throwable? = error
            while (cause != null) {
                if (cause is TlsPinMismatchException) throw cause
                cause = cause.cause
            }
            throw error
        } finally {
            conn.disconnect()
        }
    }

    fun pairClaim(baseUrl: String, bootstrapNonce: String, deviceName: String, tlsPin: String): Result<PairClaimResult> = runCatching {
        val cleanBase = baseUrl.trim().trimEnd('/')
        val body = JSONObject()
            .put("bootstrap_nonce", bootstrapNonce.trim())
            .put("device_name", deviceName.ifBlank { "Ohm1" })
        val (code, json) = requestJson("$cleanBase/pair/claim", "POST", tlsPin = tlsPin, body = body, readTimeoutMs = 8000)
        if (code != 200 || !json.optBoolean("ok", false)) {
            throw IllegalStateException(json.optString("error", "Pair failed ($code)"))
        }
        val serverId = json.optString("server_id", "")
        if (serverId.isBlank()) throw IllegalStateException("PC did not send its identity; update Ohm1 on the PC.")
        PairClaimResult(
            deviceId = json.getString("device_id"),
            deviceKey = json.getString("device_key"),
            serverId = serverId
        )
    }

    fun forgetDevice(session: PairedSession): Result<Unit> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val (code, json) = requestJson(
            "$cleanBase/devices/forget", "POST", session = session, body = JSONObject(), readTimeoutMs = 8000
        )
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code != 200 || !json.optBoolean("ok", false)) {
            throw IllegalStateException(json.optString("error", "Forget failed ($code)"))
        }
        if (json.optString("forgotten", "") != session.deviceId) throw NotYourPcException()
        Unit
    }

    /** The PC's public identity from /health. Sends no key, so it is safe to call against an unknown server. */
    fun fetchServerId(baseUrl: String, tlsPin: String): Result<String> = runCatching {
        val (code, json) = requestJson("${baseUrl.trimEnd('/')}/health", "GET", tlsPin = tlsPin, readTimeoutMs = 5000)
        if (code != 200) throw IllegalStateException("Health check failed ($code)")
        json.optString("server_id", "")
    }

    fun fetchStream(session: PairedSession, sinceSeq: Int, waitSeconds: Int = 15): Result<LiveStreamSnapshot> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val url = "$cleanBase/stream?since_seq=$sinceSeq&wait=$waitSeconds"
        val (code, json) = requestJson(url, "GET", session = session, readTimeoutMs = (waitSeconds + 5) * 1000)
        if (code == 401) throw UnauthorizedException("Device key rejected (401)")
        if (code != 200 || !json.optBoolean("ok", false)) {
            throw IllegalStateException(json.optString("error", "Stream error ($code)"))
        }
        parseStreamSnapshot(json)
    }

    fun sendReply(
        session: PairedSession,
        text: String,
        targetAgent: String?,
        shownTarget: String?,
        replyTo: String?
    ): Result<RouteSuggestion> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val body = JSONObject().put("text", text)
        if (targetAgent != null) body.put("target_agent", targetAgent)
        if (shownTarget != null) body.put("shown_target", shownTarget)
        if (replyTo != null) body.put("reply_to", replyTo)
        val (code, json) = requestJson("$cleanBase/reply", "POST", session = session, body = body, readTimeoutMs = 8000)
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code != 200 || !json.optBoolean("ok", false)) {
            throw IllegalStateException(json.optString("error", "Reply failed ($code)"))
        }
        val sug = json.optJSONObject("suggested")
        RouteSuggestion(
            agent = sug?.optString("agent")?.takeIf { it.isNotEmpty() && it != "null" },
            kind = sug?.optString("kind")?.takeIf { it.isNotEmpty() && it != "null" }
        )
    }

    fun decideCard(session: PairedSession, messageId: String, approved: Boolean): Result<RouteSuggestion> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val body = JSONObject()
            .put("message_id", messageId)
            .put("approved", approved)
        val (code, json) = requestJson("$cleanBase/decide", "POST", session = session, body = body, readTimeoutMs = 8000)
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code != 200 || !json.optBoolean("ok", false)) {
            throw IllegalStateException(json.optString("error", "Decide failed ($code)"))
        }
        val sug = json.optJSONObject("suggested")
        RouteSuggestion(
            agent = sug?.optString("agent")?.takeIf { it.isNotEmpty() && it != "null" },
            kind = sug?.optString("kind")?.takeIf { it.isNotEmpty() && it != "null" }
        )
    }

    fun clearStream(session: PairedSession): Result<Int> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val (code, json) = requestJson("$cleanBase/clear", "POST", session = session, body = JSONObject(), readTimeoutMs = 8000)
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code != 200 || !json.optBoolean("ok", false)) {
            throw IllegalStateException(json.optString("error", "Clear failed ($code)"))
        }
        json.optInt("cleared", 0)
    }

    fun tapAgent(session: PairedSession, agent: String, draftText: String): Result<RouteSuggestion> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val body = JSONObject()
            .put("agent", agent)
            .put("draft_text", draftText)
        val (code, json) = requestJson("$cleanBase/tap", "POST", session = session, body = body, readTimeoutMs = 8000)
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code != 200 || !json.optBoolean("ok", false)) {
            throw IllegalStateException(json.optString("error", "Tap failed ($code)"))
        }
        val sug = json.optJSONObject("suggested")
        RouteSuggestion(
            agent = sug?.optString("agent")?.takeIf { it.isNotEmpty() && it != "null" },
            kind = sug?.optString("kind")?.takeIf { it.isNotEmpty() && it != "null" }
        )
    }

    fun fetchSessions(session: PairedSession): Result<List<AgentSessionData>> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val (code, json) = requestJson("$cleanBase/sessions", "GET", session = session, readTimeoutMs = 8000)
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code != 200 || !json.optBoolean("ok", false)) {
            throw IllegalStateException(json.optString("error", "Sessions failed ($code)"))
        }
        WorkspaceEngine.parseSessionsJson(json)
    }

    fun renameSession(session: PairedSession, agent: String, name: String): Result<AgentSessionData> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val body = JSONObject().put("agent", agent).put("name", name)
        val (code, json) = requestJson("$cleanBase/sessions/rename", "POST", session = session, body = body, readTimeoutMs = 8000)
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code != 200 || !json.optBoolean("ok", false)) {
            throw IllegalStateException(json.optString("error", "Rename failed ($code)"))
        }
        val entryObj = json.optJSONObject("session") ?: json
        WorkspaceEngine.parseSessionEntry(entryObj)
    }

    fun fetchGitStatus(session: PairedSession): Result<GitStatusData> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val (code, json) = requestJson("$cleanBase/git/status", "GET", session = session, readTimeoutMs = 15000)
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code != 200 || !json.optBoolean("ok", false)) {
            val errCode = json.optString("error", "git_failed")
            throw IllegalStateException(WorkspaceEngine.gitErrorLine(errCode, json.optString("message", "")))
        }
        WorkspaceEngine.parseGitStatusJson(json)
    }

    fun commitGit(session: PairedSession, message: String, expect: String): Result<GitCommitOutcome> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val body = JSONObject().put("message", message).put("expect", expect)
        val (code, json) = requestJson("$cleanBase/git/commit", "POST", session = session, body = body, readTimeoutMs = 30000)
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code == 200 && json.optBoolean("ok", false)) {
            GitCommitOutcome.Committed(
                short = json.optString("short", ""),
                subject = json.optString("subject", ""),
                files = json.optInt("files", 0)
            )
        } else if (code == 409 && json.optJSONObject("status") != null) {
            GitCommitOutcome.Changed(
                status = WorkspaceEngine.parseGitStatusJson(json.getJSONObject("status")),
                message = "Files changed since you looked - here is the new list."
            )
        } else {
            val errCode = json.optString("error", "git_failed")
            GitCommitOutcome.Failed(errCode, WorkspaceEngine.gitErrorLine(errCode, json.optString("message", "")))
        }
    }

    fun fetchGitPushPreview(session: PairedSession): Result<GitPushPreviewData> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val (code, json) = requestJson("$cleanBase/git/push_preview", "GET", session = session, readTimeoutMs = 15000)
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code != 200 || !json.optBoolean("ok", false)) {
            val errCode = json.optString("error", "git_failed")
            throw IllegalStateException(WorkspaceEngine.gitErrorLine(errCode, json.optString("message", "")))
        }
        WorkspaceEngine.parseGitPushPreviewJson(json)
    }

    fun pushGit(session: PairedSession, expect: String): Result<GitPushOutcome> = runCatching {
        val cleanBase = session.baseUrl.trimEnd('/')
        val body = JSONObject().put("expect", expect)
        val (code, json) = requestJson("$cleanBase/git/push", "POST", session = session, body = body, readTimeoutMs = 125000)
        if (code == 401) throw UnauthorizedException("Unauthorized")
        if (code == 200 && json.optBoolean("ok", false)) {
            GitPushOutcome.Pushed(
                commandText = json.optString("command_text", ""),
                pushed = json.optInt("pushed", 0)
            )
        } else if (code == 409 && json.optJSONObject("preview") != null) {
            GitPushOutcome.Changed(
                preview = WorkspaceEngine.parseGitPushPreviewJson(json.getJSONObject("preview")),
                message = "Something changed since the preview - check it again."
            )
        } else {
            val errCode = json.optString("error", "git_failed")
            GitPushOutcome.Failed(errCode, WorkspaceEngine.gitErrorLine(errCode, json.optString("message", "")))
        }
    }

    fun parseStreamSnapshot(json: JSONObject): LiveStreamSnapshot {
        val seq = json.optInt("seq", 0)
        val waitingArr = json.optJSONArray("waiting_queue") ?: JSONArray()
        val askingAgents = mutableSetOf<String>()
        for (i in 0 until waitingArr.length()) {
            val w = waitingArr.optJSONObject(i) ?: continue
            val a = w.optString("agent")
            if (a.isNotEmpty()) askingAgents.add(a)
        }

        val agentsObj = json.optJSONObject("agents") ?: JSONObject()
        val agentsMap = linkedMapOf<String, AgentSpec>()
        val keys = agentsObj.keys()
        while (keys.hasNext()) {
            val id = keys.next()
            val item = agentsObj.getJSONObject(id)
            agentsMap[id] = AgentSpec(
                id = id,
                label = item.optString("label", id),
                darkColour = item.optString("colour", "#6CB6FF"),
                daylightColour = item.optString("daylight_colour", "#1D4ED8"),
                badge = item.optString("badge", id.uppercase()),
                icon = item.optString("icon", ""),
                state = if (askingAgents.contains(id)) AgentRunState.ASKING else AgentRunState.IDLE
            )
        }

        val msgsArr = json.optJSONArray("messages") ?: JSONArray()
        val msgs = mutableListOf<WorkspaceMessage>()
        for (i in 0 until msgsArr.length()) {
            val m = msgsArr.optJSONObject(i) ?: continue
            val cardObj = m.optJSONObject("card")
            val card = if (cardObj != null) {
                val recentArr = cardObj.optJSONArray("recent_actions") ?: JSONArray()
                val recent = (0 until recentArr.length()).map { recentArr.optString(it) }
                ApprovalCardData(
                    headline = cardObj.optString("headline", "Approval needed"),
                    whyStopped = cardObj.optString("why_stopped", ""),
                    exactAction = cardObj.optString("exact_action", ""),
                    readableAction = cardObj.optString("readable_action", cardObj.optString("exact_action", "")),
                    target = cardObj.optString("target", ""),
                    recentActions = recent,
                    risk = cardObj.optString("risk", "medium"),
                    // The PC's real card status (sprint 18): a card decided before the app restarted must not look actionable.
                    resolution = m.optString("card_status").takeIf { it == "approved" || it == "declined" || it == "expired" }
                        ?: cardObj.optString("resolution").takeIf { it.isNotEmpty() && it != "null" },
                    auto = m.optBoolean("auto", false),
                    asksBecause = cardObj.optJSONArray("asks_because")?.let { arr ->
                        (0 until arr.length()).map { arr.optString(it) }.filter { it.isNotBlank() }
                    } ?: emptyList()
                )
            } else null

            fun stringList(array: JSONArray?): List<String> =
                (0 until (array?.length() ?: 0)).map { array!!.optString(it) }

            val resultObj = m.optJSONObject("result")
            val result = resultObj?.let { obj ->
                val filesArr = obj.optJSONArray("files") ?: JSONArray()
                val files = (0 until filesArr.length()).mapNotNull { index ->
                    filesArr.optJSONObject(index)?.let { file ->
                        FileResultData(
                            path = file.optString("path", ""),
                            kind = file.optString("kind", ""),
                            added = file.optInt("added", 0),
                            removed = file.optInt("removed", 0)
                        )
                    }
                }
                WorkspaceResultData(
                    type = obj.optString("type", ""),
                    command = obj.optString("command", ""),
                    exitCode = if (obj.has("exit_code") && !obj.isNull("exit_code")) obj.optInt("exit_code") else null,
                    durationMs = if (obj.has("duration_ms") && !obj.isNull("duration_ms")) obj.optLong("duration_ms") else null,
                    tail = stringList(obj.optJSONArray("tail")),
                    full = stringList(obj.optJSONArray("full")),
                    files = files
                )
            }
            val planArr = m.optJSONArray("plan") ?: JSONArray()
            val plan = (0 until planArr.length()).mapNotNull { index ->
                planArr.optJSONObject(index)?.let { step ->
                    PlanStepData(step = step.optString("step", ""), status = step.optString("status", ""))
                }
            }
            val diff = WorkspaceEngine.parseTurnDiff(m.optJSONObject("diff"))

            msgs.add(
                WorkspaceMessage(
                    id = m.getString("id"),
                    agent = m.getString("agent"),
                    colour = m.optString("colour", "#E6EDF3"),
                    kind = m.getString("kind"),
                    text = m.optString("text", ""),
                    replyTo = m.optString("reply_to").takeIf { it.isNotEmpty() && it != "null" },
                    targetAgent = m.optString("target_agent").takeIf { it.isNotEmpty() && it != "null" },
                    ts = m.optLong("ts", 0L),
                    card = card,
                    result = result,
                    plan = plan,
                    diff = diff
                )
            )
        }

        val sugObj = json.optJSONObject("suggested")
        val suggested = RouteSuggestion(
            agent = sugObj?.optString("agent")?.takeIf { it.isNotEmpty() && it != "null" },
            kind = sugObj?.optString("kind")?.takeIf { it.isNotEmpty() && it != "null" }
        )
        return LiveStreamSnapshot(seq = seq, agents = agentsMap, messages = msgs, suggested = suggested)
    }
}
