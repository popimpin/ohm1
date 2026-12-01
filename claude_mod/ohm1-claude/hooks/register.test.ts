import { expect, mock, test } from 'claude-code/testing'

const DOOR_PORT = 48766
const TEST_TOKEN = 'test_agent_token_0123456789abcdefghijklmnopqrstuvwxyz'

function awayCmd(args: string) {
  return {
    command: 'away',
    args,
    origin: { kind: 'composer' as const },
    presentation: { isFullscreen: false, columns: 80 },
  }
}

function setupDoorFiles(
  on: Parameters<typeof mock.env>[0],
  options?: { doorJson?: string | null; tokenText?: string | null },
) {
  const clock = mock.clock(on, { now: 1_000 })
  mock.env(on, { USERPROFILE: 'C:\\Users\\tester' })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('command.register', () => ({ value: { command: 'away' } }))
  on('fs.read', (_, e) => {
    if (e.path.endsWith('agent_door.json')) {
      if (options?.doorJson === null) {
        throw new Error('ENOENT')
      }
      return { value: options?.doorJson ?? JSON.stringify({ port: DOOR_PORT }) }
    }
    if (e.path.endsWith('agent_token')) {
      if (options?.tokenText === null) {
        throw new Error('ENOENT')
      }
      return { value: options?.tokenText ?? `${TEST_TOKEN}\n` }
    }
    throw new Error(`Unexpected fs.read: ${e.path}`)
  })
  return clock
}

test('away off passes tool calls untouched with zero network calls', async ($, on) => {
  let httpCalls = 0
  let bashRan = 0
  setupDoorFiles(on)
  on('http.fetch', () => {
    httpCalls += 1
    return { value: { status: 200, ok: true, headers: {}, text: '{}' } }
  })
  on('tool.call', (_, e) => {
    if (e.tool === 'Bash') bashRan += 1
    return { result: { stdout: 'ok', stderr: '' } }
  })

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const res = await $.tool.call({ tool: 'Bash', command: 'echo hi' })
  expect(res.deny).toBeUndefined()
  expect(bashRan).toBe(1)
  expect(httpCalls).toBe(0)
})

test('/away on fails clearly when Ohm1 PC is not running', async ($, on) => {
  const statuses: Array<string | undefined> = []
  setupDoorFiles(on, { doorJson: null })
  on('ui.status', (_, e) => {
    statuses.push(e.text)
    return { value: undefined }
  })

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const out = await $.command.run(awayCmd('on'))
  expect(out.text).toMatch(/not running/i)
  expect(statuses[statuses.length - 1]).toBeUndefined()
})

test('read-only tools pass untouched while away without posting cards', async ($, on) => {
  let cardPosts = 0
  setupDoorFiles(on)
  on('ui.status', () => ({ value: undefined }))
  on('tool.list', () => ({
    value: [
      { name: 'mcp__docs__search', description: 'Search docs', mcp: true, isReadOnly: true },
    ],
  }))
  on('http.fetch', (_, e) => {
    if (e.url.includes('/agent/card')) cardPosts += 1
    if (e.url.includes('/agent/policy')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"freedom":"changes","project_dir":null}' } }
    }
    if (e.url.includes('/agent/inbox')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"messages":[]}' } }
    }
    if (e.url.includes('/agent/policy')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"freedom":"changes","project_dir":null}' } }
    }
    return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true}' } }
  })
  on('tool.call', () => ({ result: {} }))

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run(awayCmd('on'))

  expect((await $.tool.call({ tool: 'Read', file_path: 'a.ts' })).deny).toBeUndefined()
  expect((await $.tool.call({ tool: 'Glob', pattern: '*.ts' })).deny).toBeUndefined()
  expect((await $.tool.call({ tool: 'Grep', pattern: 'foo' })).deny).toBeUndefined()
  expect((await $.tool.call({ tool: 'mcp__docs__search', query: 'x' })).deny).toBeUndefined()
  expect(cardPosts).toBe(0)

  await $.command.run(awayCmd('off'))
})

test('gated tools run only on approved and deny on declined, expired, used, or unreachable', async ($, on) => {
  const decisionSequence = ['approved', 'declined', 'expired', 'used']
  let bashRuns = 0
  let editRuns = 0
  const postedCards: Array<Record<string, unknown>> = []
  const authHeaders: string[] = []
  let mcpRuns = 0

  setupDoorFiles(on)
  on('ui.status', () => ({ value: undefined }))
  on('tool.list', () => ({
    value: [
      { name: 'mcp__db__write', description: 'Mutate DB', mcp: true },
    ],
  }))
  on('http.fetch', (_, e) => {
    const auth = e.init?.headers?.Authorization ?? ''
    authHeaders.push(auth)
    if (e.url.includes('/agent/inbox')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"messages":[]}' } }
    }
    if (e.url.includes('/agent/policy')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"freedom":"changes","project_dir":null}' } }
    }
    if (e.url.includes('/agent/card')) {
      const raw = typeof e.init?.body === 'string' ? e.init.body : '{}'
      postedCards.push(JSON.parse(raw))
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"card_id":"card_1"}' } }
    }
    if (e.url.includes('/agent/decision')) {
      const nextStatus = decisionSequence.shift()
      if (!nextStatus) {
        throw new Error('ECONNREFUSED')
      }
      return {
        value: {
          status: 200,
          ok: true,
          headers: {},
          text: JSON.stringify({ ok: true, status: nextStatus }),
        },
      }
    }
    return { value: { status: 404, ok: false, headers: {}, text: '{}' } }
  })
  on('tool.call', (_, e) => {
    if (e.tool === 'Bash') bashRuns += 1
    if (e.tool === 'Edit') editRuns += 1
    if (e.tool === 'mcp__db__write') mcpRuns += 1
    return { result: {} }
  })

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run(awayCmd('on'))

  const approvedRes = await $.tool.call({ tool: 'Bash', command: 'npm test' })
  expect(approvedRes.deny).toBeUndefined()
  expect(bashRuns).toBe(1)
  expect(postedCards[0]?.readable_action).toBe('npm test')

  const declinedRes = await $.tool.call({ tool: 'Write', file_path: 'out.txt', content: 'hi' })
  expect(declinedRes.deny).toMatch(/Declined/i)
  expect(postedCards[1]?.readable_action).toBe('Write file: out.txt')

  const expiredRes = await $.tool.call({
    tool: 'Edit',
    file_path: 'a.ts',
    old_string: '1',
    new_string: '2',
  })
  expect(expiredRes.deny).toMatch(/expired/i)

  const usedRes = await $.tool.call({
    tool: 'Edit',
    file_path: 'a.ts',
    old_string: '1',
    new_string: '2',
  })
  expect(usedRes.deny).toMatch(/already used/i)
  expect(editRuns).toBe(0)

  const unreachableRes = await $.tool.call({ tool: 'mcp__db__write', key: 'k' })
  expect(unreachableRes.deny).toBeDefined()
  expect(mcpRuns).toBe(0)
  expect(authHeaders.every(h => h === `Bearer ${TEST_TOKEN}`)).toBe(true)

  await $.command.run(awayCmd('off'))
})

test('gated tool denies after 15 minute timeout on pending decisions', { timeoutMs: 25_000 }, async ($, on) => {
  let editRuns = 0
  const clock = setupDoorFiles(on)
  on('ui.status', () => ({ value: undefined }))
  on('http.fetch', (_, e) => {
    if (e.url.includes('/agent/inbox')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"messages":[]}' } }
    }
    if (e.url.includes('/agent/policy')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"freedom":"changes","project_dir":null}' } }
    }
    if (e.url.includes('/agent/card')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"card_id":"card_t"}' } }
    }
    if (e.url.includes('/agent/decision')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"status":"pending"}' } }
    }
    return { value: { status: 404, ok: false, headers: {}, text: '{}' } }
  })
  on('tool.call', () => {
    editRuns += 1
    return { result: {} }
  })

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run(awayCmd('on'))

  const pendingPromise = $.tool.call({
    tool: 'Edit',
    file_path: 'src/app.ts',
    old_string: 'a',
    new_string: 'b',
  })
  await clock.advance(15 * 60 * 1000 + 2_000)
  const timeoutRes = await pendingPromise
  expect(timeoutRes.deny).toMatch(/Timed out/i)
  expect(editRuns).toBe(0)

  await $.command.run(awayCmd('off'))
})

test('inbox polling submits person replies in order and turn.complete posts to /agent/say', async ($, on) => {
  const submitted: Array<{ text: string; asUser?: boolean }> = []
  const said: Array<Record<string, unknown>> = []
  let inboxPollCount = 0

  const clock = setupDoorFiles(on)
  on('ui.status', () => ({ value: undefined }))
  on('prompt.submit', (_, e) => {
    submitted.push({
      text: e.text,
      asUser: e.origin.kind === 'plugin' ? e.origin.asUser : undefined,
    })
    return { text: e.text }
  })
  on('http.fetch', (_, e) => {
    if (e.url.includes('/agent/inbox')) {
      inboxPollCount += 1
      if (inboxPollCount === 2) {
        return {
          value: {
            status: 200,
            ok: true,
            headers: {},
            text: JSON.stringify({
              ok: true,
              messages: [
                { id: 'msg_000001', text: '@claude first reply' },
                { id: 'msg_000002', text: '@claude second reply' },
              ],
            }),
          },
        }
      }
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"messages":[]}' } }
    }
    if (e.url.includes('/agent/say')) {
      const raw = typeof e.init?.body === 'string' ? e.init.body : '{}'
      said.push(JSON.parse(raw))
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"id":"msg_3"}' } }
    }
    return { value: { status: 200, ok: true, headers: {}, text: '{}' } }
  })
  on('turn.complete', (_, e) => ({ text: e.answer }))

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run(awayCmd('on'))

  await clock.advance(1600)
  expect(submitted).toEqual([
    { text: '@claude first reply', asUser: true },
    { text: '@claude second reply', asUser: true },
  ])

  await $.turn.complete({
    reason: 'answer',
    answer: 'Finished running checks.',
    durationMs: 500,
    isAborted: false,
    turnId: 'turn_1',
    usage: {
      model: 'claude-sonnet',
      input_tokens: 1,
      output_tokens: 1,
      cache_creation_input_tokens: 0,
      cache_read_input_tokens: 0,
    },
  })
  expect(said).toEqual([{ agent: 'claude', text: 'Finished running checks.' }])

  await $.command.run(awayCmd('off'))
})

test('inbox prefixes messages from another agent and leaves person or untagged messages unchanged', async ($, on) => {
  const clock = setupDoorFiles(on)
  const submitted: Array<{ text: string; asUser?: boolean }> = []
  let pollCount = 0

  on('ui.status', () => ({ value: undefined }))
  on('prompt.submit', (_, e) => {
    submitted.push({
      text: e.text,
      asUser: e.origin.kind === 'plugin' ? e.origin.asUser : undefined,
    })
    return { text: e.text }
  })
  on('http.fetch', (_, e) => {
    if (e.url.includes('/agent/inbox')) {
      pollCount += 1
      if (pollCount === 2) {
        return {
          value: {
            status: 200,
            ok: true,
            headers: {},
            text: JSON.stringify({
              ok: true,
              messages: [
                { id: 'msg_000010', text: 'check the failing test', from: 'agy' },
                { id: 'msg_000011', text: '@claude run lint', from: 'person' },
                { id: 'msg_000012', text: 'legacy message without sender' },
              ],
            }),
          },
        }
      }
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"messages":[]}' } }
    }
    return { value: { status: 200, ok: true, headers: {}, text: '{}' } }
  })

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run(awayCmd('on'))

  await clock.advance(1600)
  expect(submitted).toEqual([
    { text: '[from agy] check the failing test', asUser: true },
    { text: '@claude run lint', asUser: true },
    { text: 'legacy message without sender', asUser: true },
  ])

  await $.command.run(awayCmd('off'))
})

test('away on with messages already waiting answers the command first, then delivers them in order', async ($, on) => {
  // Live 11/27: the person's phone messages were waiting when /away on ran. The mod submitted them inside the
  // command handler, the submit failed, the command gave no answer, and the messages were lost (the probe had
  // already taken them from the inbox). Submitting while the command is still running must not happen.
  const submitted: string[] = []
  let commandRunning = false
  const clock = setupDoorFiles(on)
  on('ui.status', () => ({ value: undefined }))
  on('prompt.submit', (_, e) => {
    if (commandRunning) {
      throw new Error('cannot submit a prompt while a command is running')
    }
    submitted.push(e.text)
    return { text: e.text }
  })
  let inboxPolls = 0
  on('http.fetch', (_, e) => {
    if (e.url.includes('/agent/inbox')) {
      inboxPolls += 1
      const messages = inboxPolls === 1
        ? [{ id: 'msg_000067', text: 'waiting one', from: 'person' },
           { id: 'msg_000071', text: 'waiting two', from: 'person' }]
        : []
      return { value: { status: 200, ok: true, headers: {}, text: JSON.stringify({ ok: true, messages }) } }
    }
    return { value: { status: 200, ok: true, headers: {}, text: '{}' } }
  })

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  commandRunning = true
  const res = await $.command.run(awayCmd('on'))
  commandRunning = false
  expect(res.text).toBe('Ohm1 away mode ON. Changes will ask your phone.')
  expect(submitted).toEqual([])

  await clock.advance(1600)
  expect(submitted).toEqual(['waiting one', 'waiting two'])
  await $.command.run(awayCmd('off'))
})

test('turn.complete posts summed context tokens and turn tokens to /agent/usage without a window', async ($, on) => {
  const usagePosts: Array<Record<string, unknown>> = []
  setupDoorFiles(on)
  on('ui.status', () => ({ value: undefined }))
  on('http.fetch', (_, e) => {
    if (e.url.includes('/agent/inbox')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"messages":[]}' } }
    }
    if (e.url.includes('/agent/policy')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"freedom":"changes","project_dir":null}' } }
    }
    if (e.url.includes('/agent/usage')) {
      const raw = typeof e.init?.body === 'string' ? e.init.body : '{}'
      usagePosts.push(JSON.parse(raw))
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true}' } }
    }
    return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true}' } }
  })
  on('turn.complete', (_, e) => ({ text: e.answer }))

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run(awayCmd('on'))

  await $.turn.complete({
    reason: 'answer',
    answer: 'Done.',
    durationMs: 400,
    isAborted: false,
    turnId: 'turn_u1',
    usage: {
      model: 'claude-opus',
      input_tokens: 4000,
      output_tokens: 1200,
      cache_creation_input_tokens: 10000,
      cache_read_input_tokens: 70000,
    },
  })

  expect(usagePosts).toEqual([
    {
      agent: 'claude',
      model: 'claude-opus',
      context_tokens: 84000,
      turn_tokens: 1200,
    },
  ])
  expect(usagePosts[0]?.context_window).toBeUndefined()
  await $.command.run(awayCmd('off'))
})

test('freedom tiers: everything gates Read, folder frees in-project edits, unreachable fails closed', async ($, on) => {
  let currentPolicy: { status: number; ok: boolean; text: string } | Error = {
    status: 200,
    ok: true,
    text: JSON.stringify({ ok: true, freedom: 'everything', project_dir: 'C:\\Work\\Proj' }),
  }
  const gatedTools: string[] = []
  let toolRuns = 0

  setupDoorFiles(on)
  on('ui.status', () => ({ value: undefined }))
  on('http.fetch', (_, e) => {
    if (e.url.includes('/agent/inbox')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"messages":[]}' } }
    }
    if (e.url.includes('/agent/policy')) {
      if (currentPolicy instanceof Error) throw currentPolicy
      return { value: { ...currentPolicy, headers: {} } }
    }
    if (e.url.includes('/agent/card')) {
      const raw = typeof e.init?.body === 'string' ? e.init.body : '{}'
      gatedTools.push(String(JSON.parse(raw).tool || ''))
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"card_id":"card_p"}' } }
    }
    if (e.url.includes('/agent/decision')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"status":"declined"}' } }
    }
    return { value: { status: 200, ok: true, headers: {}, text: '{}' } }
  })
  on('tool.call', () => {
    toolRuns += 1
    return { result: {} }
  })

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run(awayCmd('on'))

  // 1. everything -> even Read is gated
  const readEverything = await $.tool.call({ tool: 'Read', file_path: 'C:\\Work\\Proj\\a.ts' })
  expect(readEverything.deny).toMatch(/Declined/i)

  // 2. folder -> inside project_dir (case-insensitive on Windows) is free; outside or Bash is gated
  currentPolicy = {
    status: 200,
    ok: true,
    text: JSON.stringify({ ok: true, freedom: 'folder', project_dir: 'C:\\Work\\Proj' }),
  }
  const insideEdit = await $.tool.call({
    tool: 'Edit',
    file_path: 'c:\\work\\proj\\src\\main.ts',
    old_string: 'a',
    new_string: 'b',
  })
  expect(insideEdit.deny).toBeUndefined()
  expect(toolRuns).toBe(1)

  const outsideWrite = await $.tool.call({
    tool: 'Write',
    file_path: 'C:\\Work\\Other\\secret.txt',
    content: 'x',
  })
  expect(outsideWrite.deny).toMatch(/Declined/i)

  const bashFolder = await $.tool.call({ tool: 'Bash', command: 'echo hi' })
  expect(bashFolder.deny).toMatch(/Declined/i)

  // 3. unreachable policy -> fail closed as everything (gates Read)
  currentPolicy = new Error('ECONNREFUSED')
  const readFailClosed = await $.tool.call({ tool: 'Read', file_path: 'C:\\Work\\Proj\\a.ts' })
  expect(readFailClosed.deny).toMatch(/Declined/i)

  expect(gatedTools).toEqual(['Read', 'Write', 'Bash', 'Read'])
  await $.command.run(awayCmd('off'))
})

test('guarded: reads pass, every edit and command goes to Ohm1 so its rule decides', async ($, on) => {
  const gatedTools: string[] = []
  setupDoorFiles(on)
  on('ui.status', () => ({ value: undefined }))
  on('http.fetch', (_, e) => {
    if (e.url.includes('/agent/inbox')) {
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"messages":[]}' } }
    }
    if (e.url.includes('/agent/policy')) {
      return {
        value: {
          status: 200, ok: true, headers: {},
          text: JSON.stringify({ ok: true, freedom: 'guarded', project_dir: 'C:\Work\Proj' }),
        },
      }
    }
    if (e.url.includes('/agent/card')) {
      const raw = typeof e.init?.body === 'string' ? e.init.body : '{}'
      gatedTools.push(String(JSON.parse(raw).tool || ''))
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"card_id":"card_g"}' } }
    }
    if (e.url.includes('/agent/decision')) {
      // The server's rule already approved the routine ones; the hook only sees the outcome.
      return { value: { status: 200, ok: true, headers: {}, text: '{"ok":true,"status":"approved"}' } }
    }
    return { value: { status: 200, ok: true, headers: {}, text: '{}' } }
  })
  let toolRuns = 0
  on('tool.call', () => {
    toolRuns += 1
    return { result: {} }
  })

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run(awayCmd('on'))

  const read = await $.tool.call({ tool: 'Read', file_path: 'C:\Work\Proj\a.ts' })
  expect(read.deny).toBeUndefined()
  const edit = await $.tool.call({ tool: 'Edit', file_path: 'C:\Work\Proj\a.ts', old_string: 'a', new_string: 'b' })
  expect(edit.deny).toBeUndefined()
  const bash = await $.tool.call({ tool: 'Bash', command: 'npm test' })
  expect(bash.deny).toBeUndefined()

  // Read never left Claude; the edit and the command both went to Ohm1 (unlike 'folder', which frees the edit).
  expect(gatedTools).toEqual(['Edit', 'Bash'])
  expect(toolRuns).toBe(3)
  await $.command.run(awayCmd('off'))
})
