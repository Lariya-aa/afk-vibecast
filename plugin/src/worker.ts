import type { Disposable, OrcaWorkerApi } from 'orca/worker'
import {
  decideAnnouncement,
  formatWithDeviceAndPrefix,
  normalizeConfig,
  type AgentStatusEvent,
  type NotifyConfig,
  type PaneTracker
} from './format'
import { loadHaCredentials, speakViaHomeAssistant, type ReadEnvFileLike } from './ha'
import type { HttpPostLike } from './http'
import {
  defaultReadAssistantReply,
  extractOrcaSessionId,
  loadLlmConfig,
  summarizeReplyViaLlm,
  type ReadAssistantReplyLike
} from './summarizer'

const STATUS_BAR_ID = 'afk-vibecast-status'
const STORAGE_LAST_KEY = 'lastAnnouncement'

interface LastAnnouncementRecord {
  at: number
  paneKey: string
  state: string
  mode: 'summary' | 'fallback' | 'short' | 'test'
  message: string
  ok: boolean
  status?: number
  error?: string
}

interface RuntimeDeps {
  httpPost?: HttpPostLike
  readEnvFile?: ReadEnvFileLike
  readAssistantReply?: ReadAssistantReplyLike
  now?: () => number
}

let testDeps: RuntimeDeps = {}
let activeDisposables: Disposable[] = []
let speechQueue: Promise<void> = Promise.resolve()

export function __setDepsForTest(deps: RuntimeDeps): void {
  testDeps = deps
}

export function __resetDepsForTest(): void {
  testDeps = {}
  speechQueue = Promise.resolve()
}

export default async function activate(orca: OrcaWorkerApi): Promise<void> {
  const paneTrackers = new Map<string, PaneTracker>()
  const workspaceCache = new Map<string, string>()
  let workspaceCacheAt = 0

  const getConfig = async (): Promise<NotifyConfig> => {
    const raw = await orca.settings.get()
    return normalizeConfig(raw)
  }

  const syncStatusBar = async (config?: NotifyConfig): Promise<void> => {
    if (!orca.host.has('statusBar.update')) return
    const cfg = config ?? (await getConfig())
    try {
      const modeTag = cfg.summaryMode === 'summary' ? 'Live' : 'Short'
      await orca.host.call('statusBar.update', {
        id: STATUS_BAR_ID,
        text: cfg.enabled ? `VibeCast·${modeTag}` : 'VibeCast Muted',
        icon: 'bell',
        tone: cfg.enabled ? 'success' : 'neutral',
        tooltip: cfg.enabled
          ? `AFK VibeCast active (${cfg.deviceLabel} / ${cfg.summaryMode}), click to mute`
          : 'AFK VibeCast muted, click to re-enable',
        visible: true
      })
    } catch (err) {
      orca.log(`statusBar.update skipped: ${err instanceof Error ? err.message : String(err)}`)
    }
  }

  const resolveWorkspaceName = async (
    workspaceId: string | null,
    workspaceListId?: string
  ): Promise<string | undefined> => {
    const targetId = workspaceListId || workspaceId
    if (!targetId) return undefined

    const nowMs = testDeps.now ? testDeps.now() : Date.now()
    const cached = workspaceCache.get(targetId)
    if (cached && nowMs - workspaceCacheAt < 30_000) {
      return cached
    }

    if (!orca.host.has('workspace.list')) return cached
    try {
      const res = await orca.host.call('workspace.list', { includeStatus: false })
      workspaceCache.clear()
      for (const ws of res.workspaces) {
        const display = ws.project || ws.name || ws.branch || ''
        if (display) {
          workspaceCache.set(ws.id, display)
        }
      }
      workspaceCacheAt = nowMs
      return workspaceCache.get(targetId)
    } catch (err) {
      orca.log(`workspace.list failed: ${err instanceof Error ? err.message : String(err)}`)
      return cached
    }
  }

  const sendSpeech = async (
    message: string,
    meta: { paneKey: string; state: string; mode: LastAnnouncementRecord['mode'] }
  ): Promise<LastAnnouncementRecord> => {
    const cfg = await getConfig()
    const nowMs = testDeps.now ? testDeps.now() : Date.now()

    let record: LastAnnouncementRecord
    try {
      const creds = await loadHaCredentials(
        {
          haUrl: cfg.haUrl,
          entityId: cfg.entityId,
          tokenFilePath: cfg.tokenFilePath
        },
        testDeps.readEnvFile
      )
      const res = await speakViaHomeAssistant(creds, message, {
        httpPost: testDeps.httpPost
      })
      record = {
        at: nowMs,
        paneKey: meta.paneKey,
        state: meta.state,
        mode: meta.mode,
        message,
        ok: res.ok,
        status: res.status,
        error: res.error
      }
    } catch (err) {
      record = {
        at: nowMs,
        paneKey: meta.paneKey,
        state: meta.state,
        mode: meta.mode,
        message,
        ok: false,
        error: err instanceof Error ? err.message : String(err)
      }
    }

    try {
      await orca.storage.set(STORAGE_LAST_KEY, {
        at: record.at,
        paneKey: record.paneKey,
        state: record.state,
        mode: record.mode,
        message: record.message,
        ok: record.ok,
        status: record.status ?? null,
        error: record.error ?? null
      })
    } catch (err) {
      orca.log(`storage.set failed: ${err instanceof Error ? err.message : String(err)}`)
    }

    if (record.ok) {
      orca.log(`spoken [${meta.state}/${meta.mode}] -> "${message}" (HTTP ${record.status ?? 200})`)
    } else {
      orca.log(`speak failed [${meta.state}/${meta.mode}] -> "${message}": ${record.error ?? 'unknown'}`)
    }
    return record
  }

  const composeSpokenMessage = async (
    event: AgentStatusEvent,
    cfg: NotifyConfig,
    projectLabel: string,
    effectiveState: AgentStatusEvent['state'],
    outcome: string | undefined,
    fallbackMessage: string
  ): Promise<{ message: string; mode: 'summary' | 'fallback' | 'short' }> => {
    if (cfg.summaryMode !== 'summary') {
      return { message: fallbackMessage, mode: 'short' }
    }

    const sessionId = extractOrcaSessionId(event)
    if (!sessionId) {
      orca.log(`summary fallback: no sessionId for pane=${event.paneKey}`)
      return { message: fallbackMessage, mode: 'fallback' }
    }

    const reader = testDeps.readAssistantReply ?? defaultReadAssistantReply
    const assistantText = await reader(cfg.orcaCliPath, sessionId)
    if (!assistantText) {
      orca.log(`summary fallback: empty assistant text for ${sessionId}`)
      return { message: fallbackMessage, mode: 'fallback' }
    }

    const llm = await loadLlmConfig(
      {
        llmEnvPath: cfg.llmEnvPath,
        llmApiUrl: cfg.llmApiUrl,
        summaryModel: cfg.summaryModel
      },
      testDeps.readEnvFile
    )

    const res = await summarizeReplyViaLlm(
      {
        llm,
        language: cfg.summaryLanguage,
        deviceLabel: cfg.deviceLabel,
        projectLabel,
        state: effectiveState,
        outcome,
        assistantText
      },
      testDeps.httpPost
    )
    if (!res.ok) {
      orca.log(`summary fallback: ${res.error}`)
      return { message: fallbackMessage, mode: 'fallback' }
    }

    return {
      message: formatWithDeviceAndPrefix(res.summary, cfg),
      mode: 'summary'
    }
  }

  const handleStatusChanged = async (event: AgentStatusEvent): Promise<void> => {
    const cfg = await getConfig()
    const workspaceName = await resolveWorkspaceName(event.workspaceId, event.workspaceListId)
    const nowMs = testDeps.now ? testDeps.now() : event.receivedAt || Date.now()

    const { decision, nextTracker } = decideAnnouncement(
      event,
      paneTrackers.get(event.paneKey),
      cfg,
      workspaceName,
      nowMs
    )
    paneTrackers.set(event.paneKey, nextTracker)

    if (!decision.shouldAnnounce || !decision.fallbackMessage) {
      orca.log(`skip pane=${event.paneKey} state=${event.state} reason=${decision.reason}`)
      return
    }

    const composed = await composeSpokenMessage(
      event,
      cfg,
      decision.projectLabel,
      decision.effectiveState,
      decision.outcome,
      decision.fallbackMessage
    )

    const speak = () =>
      sendSpeech(composed.message, {
        paneKey: event.paneKey,
        state: decision.effectiveState,
        mode: composed.mode
      }).then(() => undefined)
    const queued = speechQueue.then(speak, speak)
    speechQueue = queued.catch(() => undefined)
    await queued
  }

  const getStatusSummary = async () => {
    const cfg = await getConfig()
    const last = await orca.storage.get(STORAGE_LAST_KEY)
    return {
      enabled: cfg.enabled,
      deviceLabel: cfg.deviceLabel,
      summaryMode: cfg.summaryMode,
      summaryLanguage: cfg.summaryLanguage,
      llmEnvPath: cfg.llmEnvPath,
      llmApiUrl: cfg.llmApiUrl || '(from llm.env)',
      summaryModel: cfg.summaryModel || '(from llm.env)',
      haUrl: cfg.haUrl || '(from ha.env)',
      entityId: cfg.entityId || '(from ha.env)',
      tokenFilePath: cfg.tokenFilePath,
      announceDone: cfg.announceDone,
      announceWaiting: cfg.announceWaiting,
      announceFailures: cfg.announceFailures,
      minWorkingSeconds: cfg.minWorkingSeconds,
      cooldownSeconds: cfg.cooldownSeconds,
      quietHours: cfg.quietHours || null,
      trackedPanes: paneTrackers.size,
      lastAnnouncement: last
    }
  }

  const buildTestMessage = (cfg: NotifyConfig): string =>
    cfg.summaryLanguage === 'en'
      ? formatWithDeviceAndPrefix(`AFK VibeCast test announcement from ${cfg.deviceLabel} is working.`, cfg)
      : formatWithDeviceAndPrefix(`${cfg.deviceLabel}的 AFK VibeCast 语音播报链路测试正常。`, cfg)

  activeDisposables = [
    orca.events.on('agent.status.changed', handleStatusChanged),
    orca.settings.onDidChange(() => {
      void syncStatusBar()
    }),
    orca.commands.register('afk-vibecast.toggle', async () => {
      const cfg = await getConfig()
      const next = !cfg.enabled
      await orca.settings.set('enabled', next)
      await syncStatusBar({ ...cfg, enabled: next })
      const text = next ? 'AFK VibeCast enabled' : 'AFK VibeCast muted'
      orca.log(text)
      return text
    }),
    orca.commands.register('afk-vibecast.test', async () => {
      const cfg = await getConfig()
      const msg = buildTestMessage(cfg)
      const record = await sendSpeech(msg, { paneKey: 'manual-test', state: 'test', mode: 'test' })
      return record.ok
        ? `Test announcement sent: ${msg}`
        : `Test announcement failed: ${record.error ?? 'unknown error'}`
    }),
    orca.commands.register('afk-vibecast.status', async () => getStatusSummary()),
    orca.panels.handle('vibecast.status', async () => getStatusSummary()),
    orca.panels.handle('vibecast.setSettings', async (input) => {
      if (!input || typeof input !== 'object') {
        throw new Error('Expected JSON object of setting key/value pairs')
      }
      const updated: string[] = []
      for (const [k, v] of Object.entries(input as Record<string, unknown>)) {
        if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') {
          await orca.settings.set(k, v)
          updated.push(k)
        }
      }
      await syncStatusBar()
      return { updated, status: await getStatusSummary() }
    }),
    orca.panels.handle('vibecast.testSpeak', async (input) => {
      const customText =
        input && typeof input === 'object' && 'message' in input && typeof input.message === 'string'
          ? input.message.trim()
          : ''
      const cfg = await getConfig()
      const msg = customText || buildTestMessage(cfg)
      const record = await sendSpeech(msg, { paneKey: 'dev-request', state: 'test', mode: 'test' })
      return {
        ok: record.ok,
        status: record.status ?? null,
        error: record.error ?? null,
        message: record.message
      }
    })
  ]

  await syncStatusBar()
  orca.log('afk-vibecast worker activated')
}

export function deactivate(): void {
  for (const d of activeDisposables) {
    try {
      d.dispose()
    } catch {
      // ignore cleanup failures
    }
  }
  activeDisposables = []
}
