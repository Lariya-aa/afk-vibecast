import { afterEach, assert, mockHost, mountWorker, test } from 'orca/testing'
import { isWithinQuietHours } from './format'
import { cleanSpokenSummary, extractLatestAssistantText, extractOrcaSessionId } from './summarizer'
import * as main from './worker'

afterEach(() => {
  main.__resetDepsForTest()
})

const BASE_SETTINGS = {
  enabled: true,
  deviceLabel: 'Desktop',
  summaryMode: 'summary',
  summaryLanguage: 'zh',
  llmEnvPath: '~/.config/afk-vibecast/llm.env',
  llmApiUrl: '',
  summaryModel: '',
  orcaCliPath: '/Applications/Orca.app/Contents/Resources/bin/orca',
  haUrl: '',
  entityId: '',
  tokenFilePath: '~/.config/afk-vibecast/ha.env',
  announceDone: true,
  announceWaiting: true,
  announceFailures: true,
  minWorkingSeconds: 3,
  cooldownSeconds: 15,
  quietHours: '',
  prefix: ''
}

const MOCK_ENV_FILES: Record<string, string> = {
  'ha.env':
    'HASS_URL=http://192.0.2.10:8123\nHASS_TOKEN=test-ha-token\nSPEAKER_ENTITY_ID=notify.demo_speaker_play_text\n',
  'llm.env':
    'LLM_API_URL=http://127.0.0.1:11434/v1\nLLM_API_KEY=test-llm-key\nLLM_MODEL=demo-flash\nLLM_REASONING_EFFORT=low\n'
}

const mockReadEnvFile = async (p: string): Promise<string> => {
  if (p.endsWith('ha.env')) return MOCK_ENV_FILES['ha.env']
  if (p.endsWith('llm.env')) return MOCK_ENV_FILES['llm.env']
  throw new Error(`unexpected env path: ${p}`)
}

test('summarizes final assistant reply via LLM and speaks via Home Assistant', async () => {
  const haCalls: { url: string; body: string; auth: string }[] = []
  const llmCalls: { url: string; body: string; auth: string }[] = []
  const readCalls: string[] = []
  let now = 1_700_000_000_000

  main.__setDepsForTest({
    now: () => now,
    readEnvFile: mockReadEnvFile,
    readAssistantReply: async (_cli, sid) => {
      readCalls.push(sid)
      return '### Test Report\n- All 24 unit tests passed\n- Refactored `src/checkout.ts`\nReady for review.'
    },
    httpPost: async (url, opts) => {
      if (url.includes('/v1/chat/completions')) {
        llmCalls.push({ url, body: opts.body, auth: opts.headers?.Authorization ?? '' })
        return {
          ok: true,
          status: 200,
          body: JSON.stringify({
            choices: [
              {
                message: {
                  content: '好的，Desktop的my-app已完成结算模块重构，24项单测全部通过，等你复核。'
                }
              }
            ]
          })
        }
      }
      haCalls.push({ url, body: opts.body, auth: opts.headers?.Authorization ?? '' })
      return { ok: true, status: 200, body: '[]' }
    }
  })

  const host = mockHost({
    capabilities: ['agent:read', 'workspace:read', 'settings:own', 'storage:own'],
    settings: BASE_SETTINGS,
    results: {
      'workspace.list': {
        workspaces: [
          {
            id: 'ws-app',
            kind: 'worktree',
            name: 'main',
            project: 'my-app',
            path: '/Users/alice/projects/my-app',
            branch: 'main',
            hostId: 'local'
          }
        ],
        truncated: false
      }
    }
  })

  const worker = await mountWorker(main, { host })
  const paneKey =
    'structured-agent-session-11111111-2222-3333-4444-555555555555:aaaaaaa1-bbbb-cccc-dddd-eeeeeeeeeeee'

  await worker.emit('agent.status.changed', {
    workspaceId: 'ws-app',
    paneKey,
    title: 'Codex',
    state: 'working',
    receivedAt: now
  })
  assert.equal(haCalls.length, 0)

  now += 6000
  await worker.emit('agent.status.changed', {
    workspaceId: 'ws-app',
    paneKey,
    title: 'Codex',
    state: 'done',
    receivedAt: now,
    mainAgent: { state: 'done', outcome: 'success', stateStartedAt: now }
  })

  assert.deepEqual(readCalls, ['orca_session_id:11111111-2222-3333-4444-555555555555'])
  assert.equal(llmCalls.length, 1)
  assert.equal(llmCalls[0].auth, 'Bearer test-llm-key')
  assert.equal(haCalls.length, 1)
  assert.equal(haCalls[0].auth, 'Bearer test-ha-token')
  const payload = JSON.parse(haCalls[0].body)
  assert.equal(payload.entity_id, 'notify.demo_speaker_play_text')
  assert.equal(
    payload.message,
    'Desktop的my-app已完成结算模块重构，24项单测全部通过，等你复核。'
  )
  assert.deepEqual(worker.refusals, [])

  await worker.deactivate()
})

test('falls back cleanly to short announcement when LLM fails (English mode)', async () => {
  const haCalls: { body: string }[] = []
  let now = 1_700_000_000_000

  main.__setDepsForTest({
    now: () => now,
    readEnvFile: mockReadEnvFile,
    readAssistantReply: async () => 'All tests passed.',
    httpPost: async (url, opts) => {
      if (url.includes('/v1/chat/completions')) {
        return { ok: false, status: 503, body: 'upstream unavailable' }
      }
      haCalls.push({ body: opts.body })
      return { ok: true, status: 200, body: '[]' }
    }
  })

  const host = mockHost({
    capabilities: ['agent:read', 'workspace:read', 'settings:own', 'storage:own'],
    settings: { ...BASE_SETTINGS, deviceLabel: 'Laptop', summaryLanguage: 'en' },
    results: { 'workspace.list': { workspaces: [], truncated: false } }
  })

  const worker = await mountWorker(main, { host })

  await worker.emit('agent.status.changed', {
    workspaceId: null,
    paneKey: 'structured-agent-session-22222222-3333-4444-5555-666666666666:abc',
    title: 'api-server',
    state: 'done',
    receivedAt: now
  })

  assert.equal(haCalls.length, 1)
  assert.equal(JSON.parse(haCalls[0].body).message, 'api-server on Laptop has finished.')
  assert.deepEqual(worker.refusals, [])

  await worker.deactivate()
})

test('short mode skips LLM, skips short tasks, and supports toggle mute', async () => {
  const haCalls: { body: string }[] = []
  let llmCount = 0
  let now = 1_700_000_000_000

  main.__setDepsForTest({
    now: () => now,
    readEnvFile: mockReadEnvFile,
    readAssistantReply: async () => 'should not be read in short mode',
    httpPost: async (url, opts) => {
      if (url.includes('/v1/chat/completions')) {
        llmCount += 1
        return { ok: true, status: 200, body: '{}' }
      }
      haCalls.push({ body: opts.body })
      return { ok: true, status: 200, body: '[]' }
    }
  })

  const host = mockHost({
    capabilities: ['agent:read', 'workspace:read', 'settings:own', 'storage:own'],
    settings: { ...BASE_SETTINGS, summaryMode: 'short', minWorkingSeconds: 5 },
    results: { 'workspace.list': { workspaces: [], truncated: false } }
  })

  const worker = await mountWorker(main, { host })

  await worker.emit('agent.status.changed', {
    workspaceId: null,
    paneKey: 'pane-short',
    title: 'Codex',
    state: 'working',
    receivedAt: now
  })
  now += 1000
  await worker.emit('agent.status.changed', {
    workspaceId: null,
    paneKey: 'pane-short',
    title: 'Codex',
    state: 'done',
    receivedAt: now,
    mainAgent: { state: 'done', outcome: 'success', stateStartedAt: now }
  })
  assert.equal(haCalls.length, 0)

  now += 1000
  await worker.emit('agent.status.changed', {
    workspaceId: null,
    paneKey: 'pane-wait',
    title: 'Claude',
    state: 'blocked',
    receivedAt: now
  })
  assert.equal(llmCount, 0)
  assert.equal(haCalls.length, 1)
  assert.equal(JSON.parse(haCalls[0].body).message, 'Desktop的Claude正在等你确认。')

  const toggleRes = await worker.command('afk-vibecast.toggle')
  assert.equal(toggleRes, 'AFK VibeCast muted')
  now += 20_000
  await worker.emit('agent.status.changed', {
    workspaceId: null,
    paneKey: 'pane-muted',
    title: 'Codex',
    state: 'done',
    receivedAt: now
  })
  assert.equal(haCalls.length, 1)
  assert.deepEqual(worker.refusals, [])

  await worker.deactivate()
})

test('helpers parse session IDs, assistant JSON, spoken cleanup, and quiet hours', () => {
  assert.equal(
    extractOrcaSessionId({
      paneKey: 'structured-agent-session-11111111-2222-3333-4444-555555555555:foo'
    }),
    'orca_session_id:11111111-2222-3333-4444-555555555555'
  )
  assert.equal(
    extractOrcaSessionId({ paneKey: 'tab:pane', sessionId: 'abc-123' }),
    'orca_session_id:abc-123'
  )
  assert.equal(
    extractLatestAssistantText(
      JSON.stringify({
        result: {
          entries: [
            { kind: 'message', role: 'user', text: 'hi' },
            { kind: 'message', role: 'assistant', text: 'old reply' },
            { kind: 'tool', name: 'run' },
            { kind: 'message', role: 'assistant', text: 'latest summary' }
          ]
        }
      })
    ),
    'latest summary'
  )
  assert.equal(
    cleanSpokenSummary('<think>internal</think>总结如下：**Desktop的my-app** 已完成 `3` 项修复。', 'zh'),
    'Desktop的my-app 已完成 3 项修复。'
  )
  assert.equal(
    cleanSpokenSummary("Here's the summary: Desktop my-app passed all 12 tests.", 'en'),
    'Desktop my-app passed all 12 tests.'
  )
  assert.equal(isWithinQuietHours('23:00-08:00', new Date(2026, 11, 20, 23, 30)), true)
  assert.equal(isWithinQuietHours('23:00-08:00', new Date(2026, 11, 20, 12, 0)), false)
})
