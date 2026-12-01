import type { EngineInterface, Register, ToolCallInput } from 'claude-code'

const AGENT_NAME = 'claude'
const STATUS_AWAY = 'Ohm1: away · phone in control'
const DECISION_TIMEOUT_MS = 15 * 60 * 1000
const DECISION_WAIT_SECONDS = 25
const DECISION_RETRY_MS = 1000
const INBOX_POLL_MS = 1500

const GATED_BUILTINS = new Set([
  'Bash',
  'PowerShell',
  'Write',
  'Edit',
  'MultiEdit',
  'NotebookEdit',
])

const READ_ONLY_BUILTINS = new Set([
  'Read',
  'Glob',
  'Grep',
  'WebFetch',
  'WebSearch',
  'TodoWrite',
])

type DoorConfig = {
  port: number
  token: string
}

type InboxMessage = {
  id: string
  text: string
  ts?: number
  from?: string
}

function joinPath(base: string, child: string): string {
  return `${base.replace(/[/\\]+$/, '')}/${child}`
}

async function resolveStateDir($: EngineInterface): Promise<string | undefined> {
  const userProfile = await $.env.get('USERPROFILE')
  const home = userProfile || (await $.env.get('HOME'))
  if (!home || !home.trim()) {
    return undefined
  }
  return joinPath(home.trim(), '.ohm-alnoe')
}

async function readDoorConfig($: EngineInterface): Promise<DoorConfig | undefined> {
  const stateDir = await resolveStateDir($)
  if (!stateDir) {
    return undefined
  }
  let doorRaw: string
  let tokenRaw: string
  try {
    doorRaw = await $.fs.read(joinPath(stateDir, 'agent_door.json'))
    tokenRaw = await $.fs.read(joinPath(stateDir, 'agent_token'))
  } catch {
    return undefined
  }
  let port = 0
  try {
    const parsed = JSON.parse(doorRaw) as { port?: unknown }
    if (typeof parsed?.port === 'number' && Number.isInteger(parsed.port) && parsed.port > 0) {
      port = parsed.port
    }
  } catch {
    return undefined
  }
  const token = tokenRaw.trim()
  if (port <= 0 || token.length < 32) {
    return undefined
  }
  return { port, token }
}

async function doorFetch(
  $: EngineInterface,
  door: DoorConfig,
  path: string,
  init?: { method?: string; body?: unknown },
): Promise<{ status: number; ok: boolean; json: Record<string, unknown> | undefined }> {
  const headers: Record<string, string> = {
    Authorization: `Bearer ${door.token}`,
  }
  let body: string | undefined
  if (init?.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(init.body)
  }
  const res = await $.http.fetch(`http://127.0.0.1:${door.port}${path}`, {
    method: init?.method ?? 'GET',
    headers,
    body,
  })
  let json: Record<string, unknown> | undefined
  try {
    json = JSON.parse(res.text || '{}') as Record<string, unknown>
  } catch {
    json = undefined
  }
  return { status: res.status, ok: res.ok, json }
}

function formatReadableAction(e: ToolCallInput): string {
  const record = e as Record<string, unknown>
  if (e.tool === 'Bash' || e.tool === 'PowerShell') {
    const cmd = typeof record.command === 'string' ? record.command.trim() : ''
    return cmd || e.tool
  }
  if (e.tool === 'Write') {
    const path = typeof record.file_path === 'string' ? record.file_path.trim() : ''
    return path ? `Write file: ${path}` : 'Write file'
  }
  if (e.tool === 'Edit' || String(e.tool) === 'MultiEdit') {
    const path = typeof record.file_path === 'string' ? record.file_path.trim() : ''
    return path ? `Edit file: ${path}` : 'Edit file'
  }
  if (e.tool === 'NotebookEdit') {
    const path = typeof record.notebook_path === 'string' ? record.notebook_path.trim() : ''
    return path ? `Edit notebook: ${path}` : 'Edit notebook'
  }
  return e.tool
}

function formatExactAction(e: ToolCallInput): string {
  const input: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(e as Record<string, unknown>)) {
    if (k === 'tool' || k === 'tool_use_id' || k === 'agentId' || k === 'consent' || k === 'requestMeta') {
      continue
    }
    input[k] = v
  }
  return JSON.stringify({ tool: e.tool, input })
}

const FILE_TOOLS = new Set(['Write', 'Edit', 'MultiEdit', 'NotebookEdit'])

// 'guarded' (Sprint 32): gate like 'changes'; Ohm1's rule answers the routine cards and sends only the ones you'd
// regret to the phone, so the hook stays simple and the decision lives in one place.
type FreedomTier = 'everything' | 'changes' | 'guarded' | 'folder'

type AgentPolicy = {
  freedom: FreedomTier
  projectDir: string | undefined
}

function normalizePathSegments(raw: string): { root: string; parts: string[]; isWindows: boolean } {
  const winDrive = /^[A-Za-z]:/.test(raw) || raw.includes('\\')
  const slashed = raw.replace(/\\/g, '/')
  const isUnc = slashed.startsWith('//')
  const parts: string[] = []
  let root = ''
  let rest = slashed
  if (/^[A-Za-z]:\//.test(slashed)) {
    root = slashed.slice(0, 2).toLowerCase() + '/'
    rest = slashed.slice(3)
  } else if (/^[A-Za-z]:/.test(slashed)) {
    root = slashed.slice(0, 2).toLowerCase() + '/'
    rest = slashed.slice(2)
  } else if (isUnc) {
    root = '//'
    rest = slashed.slice(2)
  } else if (slashed.startsWith('/')) {
    root = '/'
    rest = slashed.slice(1)
  }
  for (const seg of rest.split('/')) {
    if (!seg || seg === '.') continue
    if (seg === '..') {
      if (parts.length > 0 && parts[parts.length - 1] !== '..') {
        parts.pop()
      } else if (!root) {
        parts.push('..')
      }
      continue
    }
    parts.push(winDrive ? seg.toLowerCase() : seg)
  }
  return { root, parts, isWindows: winDrive }
}

function isPathInsideProject(targetPath: unknown, projectDir: string | undefined): boolean {
  if (typeof targetPath !== 'string' || !targetPath.trim() || !projectDir || !projectDir.trim()) {
    return false
  }
  const base = normalizePathSegments(projectDir.trim())
  if (!base.root) return false
  const rawTarget = targetPath.trim()
  const parsedTarget = normalizePathSegments(rawTarget)
  let targetParts: string[]
  let targetRoot: string
  if (parsedTarget.root) {
    targetRoot = parsedTarget.root
    targetParts = parsedTarget.parts
    if (base.isWindows || parsedTarget.isWindows) {
      targetParts = targetParts.map(p => p.toLowerCase())
      base.parts = base.parts.map(p => p.toLowerCase())
    }
  } else {
    targetRoot = base.root
    const combined = base.parts.concat(parsedTarget.parts)
    const resolved: string[] = []
    for (const seg of combined) {
      if (seg === '..') {
        if (resolved.length === 0) return false
        resolved.pop()
      } else {
        resolved.push(base.isWindows ? seg.toLowerCase() : seg)
      }
    }
    targetParts = resolved
  }
  if (targetRoot !== base.root || targetParts.length < base.parts.length) {
    return false
  }
  for (let i = 0; i < base.parts.length; i += 1) {
    if (targetParts[i] !== base.parts[i]) return false
  }
  return true
}

function targetPathForTool(e: ToolCallInput): unknown {
  const record = e as Record<string, unknown>
  if (e.tool === 'NotebookEdit') {
    return record.notebook_path
  }
  return record.file_path
}

async function fetchAgentPolicy($: EngineInterface, door: DoorConfig): Promise<AgentPolicy> {
  try {
    const res = await doorFetch($, door, `/agent/policy?agent=${AGENT_NAME}`)
    if (!res.ok || !res.json) {
      return { freedom: 'everything', projectDir: undefined }
    }
    const rawFreedom = res.json.freedom
    const freedom: FreedomTier =
      rawFreedom === 'changes' || rawFreedom === 'guarded' || rawFreedom === 'folder' || rawFreedom === 'everything'
        ? rawFreedom
        : 'everything'
    const projectDir =
      typeof res.json.project_dir === 'string' && res.json.project_dir.trim()
        ? res.json.project_dir.trim()
        : undefined
    return { freedom, projectDir }
  } catch {
    return { freedom: 'everything', projectDir: undefined }
  }
}

async function shouldGateTool($: EngineInterface, e: ToolCallInput, policy: AgentPolicy): Promise<boolean> {
  if (policy.freedom === 'everything') {
    return true
  }
  if (READ_ONLY_BUILTINS.has(e.tool)) {
    return false
  }
  if (policy.freedom === 'folder' && FILE_TOOLS.has(String(e.tool))) {
    if (isPathInsideProject(targetPathForTool(e), policy.projectDir)) {
      return false
    }
    return true
  }
  if (GATED_BUILTINS.has(e.tool)) {
    return true
  }
  const tools = await $.tool.list()
  const info = tools.find((item: { name: string }) => item.name === e.tool)
  if (info?.isReadOnly === true) {
    return false
  }
  return true
}

async function submitMessages(
  $: EngineInterface,
  rawMessages: unknown,
  isAway: () => boolean,
): Promise<void> {
  if (!Array.isArray(rawMessages)) {
    return
  }
  for (const item of rawMessages) {
    if (!isAway()) {
      break
    }
    const msg = item as Partial<InboxMessage>
    const text = typeof msg?.text === 'string' ? msg.text.trim() : ''
    if (text) {
      const sender = typeof msg?.from === 'string' ? msg.from.trim() : ''
      const outbound = sender && sender !== 'person' ? `[from ${sender}] ${text}` : text
      await $.prompt.submit({ text: outbound, asUser: true })
    }
  }
}

type PollState = {
  away: boolean
  polling: boolean
  timer: { cancel: () => void } | undefined
  // Messages taken from the inbox by /away on. A command.run hook cannot submit prompts (it holds the turn),
  // so they wait here and the next poll tick delivers them, before it asks the door for more.
  pending: unknown[]
}

async function pollInboxOnce($: EngineInterface, state: PollState): Promise<void> {
  if (!state.away || state.polling) {
    return
  }
  state.polling = true
  try {
    if (state.pending.length) {
      const waiting = state.pending
      state.pending = []
      await submitMessages($, waiting, () => state.away)
    }
    const door = await readDoorConfig($)
    if (!door || !state.away) {
      return
    }
    const res = await doorFetch($, door, `/agent/inbox?agent=${AGENT_NAME}&wait=0`)
    if (res.ok && res.json) {
      await submitMessages($, res.json.messages, () => state.away)
    }
  } catch {
    // Transient poll errors are ignored; next tick retries.
  } finally {
    state.polling = false
  }
}

export const register: Register = on => {
  const state: PollState = {
    away: false,
    polling: false,
    timer: undefined,
    pending: [],
  }

  function stopPolling(): void {
    if (state.timer) {
      state.timer.cancel()
      state.timer = undefined
    }
    state.polling = false
  }

  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'away',
      description: 'Hand control to your paired Ohm1 phone (/away on | off | status)',
      argumentHint: 'on | off | status',
    })
    return next(e)
  })

  on('session.end', ($, e, next) => {
    state.away = false
    stopPolling()
    $.ui.status(undefined)
    return next(e)
  })

  on('command.run', { command: 'away' }, async ($, e) => {
    const arg = (e.args || '').trim().toLowerCase()
    if (!arg || arg === 'status') {
      return {
        text: state.away
          ? 'Ohm1 away mode is ON (phone in control).'
          : 'Ohm1 away mode is OFF.',
      }
    }
    if (arg === 'off') {
      state.away = false
      stopPolling()
      $.ui.status(undefined)
      return { text: 'Ohm1 away mode OFF. Normal local control restored.' }
    }
    if (arg === 'on') {
      const door = await readDoorConfig($)
      if (!door) {
        state.away = false
        stopPolling()
        $.ui.status(undefined)
        return { text: 'Ohm1 PC is not running (agent_door.json or agent_token not found).' }
      }
      let probe: { status: number; ok: boolean; json: Record<string, unknown> | undefined }
      try {
        probe = await doorFetch($, door, `/agent/inbox?agent=${AGENT_NAME}&wait=0`)
      } catch {
        state.away = false
        stopPolling()
        $.ui.status(undefined)
        return { text: 'Ohm1 PC is not answering. Start Ohm1 PC and try /away on again.' }
      }
      if (!probe.ok) {
        state.away = false
        stopPolling()
        $.ui.status(undefined)
        return { text: `Ohm1 PC refused connection (status ${probe.status}).` }
      }
      state.away = true
      $.ui.status(STATUS_AWAY)
      await fetchAgentPolicy($, door)
      state.pending = [...state.pending, ...(Array.isArray(probe.json?.messages) ? (probe.json?.messages as unknown[]) : [])]
      stopPolling()
      state.timer = $.clock.every(INBOX_POLL_MS, () => {
        void pollInboxOnce($, state)
      })
      return { text: 'Ohm1 away mode ON. Changes will ask your phone.' }
    }
    return { text: 'Usage: /away on | /away off | /away status' }
  })

  on('tool.call', async ($, e, next) => {
    if (!state.away) {
      return next(e)
    }
    const door = await readDoorConfig($)
    if (!door) {
      return { deny: 'Ohm1 PC is not running; blocked while away mode is on.' }
    }
    const policy = await fetchAgentPolicy($, door)
    const gated = await shouldGateTool($, e, policy)
    if (!gated) {
      return next(e)
    }
    const cardPayload = {
      agent: AGENT_NAME,
      tool: e.tool,
      readable_action: formatReadableAction(e),
      exact_action: formatExactAction(e),
      why: `Claude wants to run ${e.tool}`,
      target: 'Claude Code',
    }
    let cardId = ''
    try {
      const created = await doorFetch($, door, '/agent/card', { method: 'POST', body: cardPayload })
      if (!created.ok || typeof created.json?.card_id !== 'string' || !created.json.card_id) {
        return { deny: 'Ohm1 PC rejected the approval request while away mode is on.' }
      }
      cardId = created.json.card_id
    } catch {
      return { deny: 'Ohm1 PC is unreachable; blocked while away mode is on.' }
    }

    const deadline = (await $.clock.now()) + DECISION_TIMEOUT_MS
    while (true) {
      const beforePoll = await $.clock.now()
      let poll: { status: number; ok: boolean; json: Record<string, unknown> | undefined }
      try {
        const pollDoor = await readDoorConfig($)
        if (!pollDoor) {
          return { deny: 'Ohm1 PC stopped while waiting for phone approval.' }
        }
        poll = await doorFetch(
          $,
          pollDoor,
          `/agent/decision?card_id=${encodeURIComponent(cardId)}&wait=${DECISION_WAIT_SECONDS}`,
        )
      } catch {
        return { deny: 'Lost connection to Ohm1 PC while waiting for phone approval.' }
      }
      if (!poll.ok || !poll.json) {
        return { deny: 'Ohm1 PC returned an error while waiting for phone approval.' }
      }
      const decision = poll.json.status
      if (decision === 'approved') {
        return next(e)
      }
      if (decision === 'declined') {
        return { deny: 'Declined on Ohm1 phone.' }
      }
      if (decision === 'expired') {
        return { deny: 'Approval card expired before a decision was made.' }
      }
      if (decision === 'used') {
        return { deny: 'Approval card was already used.' }
      }
      if (decision !== 'pending') {
        return { deny: `Unexpected Ohm1 approval state (${String(decision)}).` }
      }
      const now = await $.clock.now()
      const remaining = deadline - now
      if (remaining <= 0) {
        return { deny: 'Timed out after 15 minutes waiting for Ohm1 phone approval.' }
      }
      const elapsed = now - beforePoll
      const backoff = elapsed >= 5000 ? DECISION_RETRY_MS : 25_000
      await $.clock.sleep(Math.min(backoff, remaining), { signal: next.signal })
    }
  }).catch(($, e, next) => {
    if (next.called) {
      return next(e)
    }
    return state.away
      ? { deny: 'Ohm1 away mode guard failed (failing closed).' }
      : next(e)
  })

  on('turn.complete', async ($, e, next) => {
    const res = await next(e)
    if (!state.away) {
      return res
    }
    try {
      const door = await readDoorConfig($)
      if (!door) {
        return res
      }
      const text = (e.answer || res?.text || '').trim()
      if (text) {
        await doorFetch($, door, '/agent/say', {
          method: 'POST',
          body: { agent: AGENT_NAME, text },
        })
      }
      const rawUsage = (e as {
        usage?: {
          model?: unknown
          input_tokens?: unknown
          output_tokens?: unknown
          cache_read_input_tokens?: unknown
          cache_creation_input_tokens?: unknown
        }
      }).usage
      if (
        rawUsage &&
        typeof rawUsage.model === 'string' &&
        rawUsage.model.trim() &&
        typeof rawUsage.input_tokens === 'number' &&
        Number.isInteger(rawUsage.input_tokens) &&
        rawUsage.input_tokens >= 0
      ) {
        const cacheRead =
          typeof rawUsage.cache_read_input_tokens === 'number' &&
          Number.isInteger(rawUsage.cache_read_input_tokens) &&
          rawUsage.cache_read_input_tokens >= 0
            ? rawUsage.cache_read_input_tokens
            : 0
        const cacheCreate =
          typeof rawUsage.cache_creation_input_tokens === 'number' &&
          Number.isInteger(rawUsage.cache_creation_input_tokens) &&
          rawUsage.cache_creation_input_tokens >= 0
            ? rawUsage.cache_creation_input_tokens
            : 0
        const payload: Record<string, unknown> = {
          agent: AGENT_NAME,
          model: rawUsage.model.trim(),
          context_tokens: rawUsage.input_tokens + cacheRead + cacheCreate,
        }
        if (
          typeof rawUsage.output_tokens === 'number' &&
          Number.isInteger(rawUsage.output_tokens) &&
          rawUsage.output_tokens >= 0
        ) {
          payload.turn_tokens = rawUsage.output_tokens
        }
        await doorFetch($, door, '/agent/usage', {
          method: 'POST',
          body: payload,
        })
      }
    } catch {
      // Best-effort relay of completed turn message and usage.
    }
    return res
  })
}
