import type { PluginEvents } from 'orca/worker'

export type AgentStatusEvent = PluginEvents['agent.status.changed']

export interface NotifyConfig {
  enabled: boolean
  deviceLabel: string
  summaryMode: 'summary' | 'short'
  summaryLanguage: 'zh' | 'en'
  llmEnvPath: string
  llmApiUrl: string
  summaryModel: string
  orcaCliPath: string
  haUrl: string
  entityId: string
  tokenFilePath: string
  announceDone: boolean
  announceWaiting: boolean
  announceFailures: boolean
  minWorkingSeconds: number
  cooldownSeconds: number
  quietHours: string
  prefix: string
}

export interface PaneTracker {
  lastState?: AgentStatusEvent['state']
  workingStartedAt?: number
  lastAnnouncedAt?: number
  lastAnnouncedState?: AgentStatusEvent['state']
}

export interface AnnouncementDecision {
  shouldAnnounce: boolean
  reason: string
  effectiveState: AgentStatusEvent['state']
  outcome?: NonNullable<AgentStatusEvent['mainAgent']>['outcome']
  projectLabel: string
  fallbackMessage?: string
}

export const DEFAULT_CONFIG: NotifyConfig = {
  enabled: true,
  deviceLabel: 'Local',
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

export function normalizeConfig(raw: Record<string, unknown>): NotifyConfig {
  const str = (key: keyof NotifyConfig, fallback: string): string => {
    const value = raw[key]
    return typeof value === 'string' ? value.trim() : fallback
  }
  const bool = (key: keyof NotifyConfig, fallback: boolean): boolean => {
    const value = raw[key]
    return typeof value === 'boolean' ? value : fallback
  }
  const int = (key: keyof NotifyConfig, fallback: number, min: number, max: number): number => {
    const value = raw[key]
    if (typeof value !== 'number' || !Number.isFinite(value)) return fallback
    return Math.min(max, Math.max(min, Math.floor(value)))
  }

  const rawMode = str('summaryMode', DEFAULT_CONFIG.summaryMode)
  const summaryMode: 'summary' | 'short' = rawMode === 'short' ? 'short' : 'summary'
  const rawLang = str('summaryLanguage', DEFAULT_CONFIG.summaryLanguage)
  const summaryLanguage: 'zh' | 'en' = rawLang === 'en' ? 'en' : 'zh'

  return {
    enabled: bool('enabled', DEFAULT_CONFIG.enabled),
    deviceLabel: str('deviceLabel', DEFAULT_CONFIG.deviceLabel) || DEFAULT_CONFIG.deviceLabel,
    summaryMode,
    summaryLanguage,
    llmEnvPath: str('llmEnvPath', DEFAULT_CONFIG.llmEnvPath) || DEFAULT_CONFIG.llmEnvPath,
    llmApiUrl: str('llmApiUrl', DEFAULT_CONFIG.llmApiUrl),
    summaryModel: str('summaryModel', DEFAULT_CONFIG.summaryModel),
    orcaCliPath: str('orcaCliPath', DEFAULT_CONFIG.orcaCliPath) || DEFAULT_CONFIG.orcaCliPath,
    haUrl: str('haUrl', DEFAULT_CONFIG.haUrl),
    entityId: str('entityId', DEFAULT_CONFIG.entityId),
    tokenFilePath: str('tokenFilePath', DEFAULT_CONFIG.tokenFilePath) || DEFAULT_CONFIG.tokenFilePath,
    announceDone: bool('announceDone', DEFAULT_CONFIG.announceDone),
    announceWaiting: bool('announceWaiting', DEFAULT_CONFIG.announceWaiting),
    announceFailures: bool('announceFailures', DEFAULT_CONFIG.announceFailures),
    minWorkingSeconds: int('minWorkingSeconds', DEFAULT_CONFIG.minWorkingSeconds, 0, 3600),
    cooldownSeconds: int('cooldownSeconds', DEFAULT_CONFIG.cooldownSeconds, 0, 600),
    quietHours: str('quietHours', DEFAULT_CONFIG.quietHours),
    prefix: str('prefix', DEFAULT_CONFIG.prefix)
  }
}

export function isWithinQuietHours(windowSpec: string, now: Date): boolean {
  const match = /^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$/.exec(windowSpec)
  if (!match) return false
  const startH = Number(match[1])
  const startM = Number(match[2])
  const endH = Number(match[3])
  const endM = Number(match[4])
  if (startH > 23 || endH > 23 || startM > 59 || endM > 59) {
    return false
  }
  const startMinutes = startH * 60 + startM
  const endMinutes = endH * 60 + endM
  if (startMinutes === endMinutes) return false

  const currentMinutes = now.getHours() * 60 + now.getMinutes()
  if (startMinutes < endMinutes) {
    return currentMinutes >= startMinutes && currentMinutes < endMinutes
  }
  return currentMinutes >= startMinutes || currentMinutes < endMinutes
}

export function sanitizeSpokenFragment(raw: string | undefined | null, maxLen = 20): string {
  if (!raw) return ''
  const cleaned = raw
    .replace(/https?:\/\/\S+/g, '')
    .replace(/[`*_~#[\]()<>|\\/{}]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  if (!cleaned) return ''
  if (/^[0-9a-f-]{16,}$/i.test(cleaned)) return ''
  return cleaned.length > maxLen ? `${cleaned.slice(0, maxLen)}…` : cleaned
}

export function buildTaskLabel(
  workspaceName: string | undefined,
  title: string | undefined,
  lang: 'zh' | 'en' = 'zh'
): string {
  const ws = sanitizeSpokenFragment(workspaceName, 16)
  const cleanTitle = sanitizeSpokenFragment(title, 20)
  if (lang === 'en') {
    if (ws && cleanTitle && ws.toLowerCase() !== cleanTitle.toLowerCase()) {
      return `${cleanTitle} in ${ws}`
    }
    if (ws) return ws
    if (cleanTitle) return cleanTitle
    return 'background task'
  }
  if (ws && cleanTitle && ws.toLowerCase() !== cleanTitle.toLowerCase()) {
    return `${ws}的${cleanTitle}`
  }
  if (ws) return `${ws}的任务`
  if (cleanTitle) return cleanTitle
  return '后台任务'
}

export function formatWithDeviceAndPrefix(
  body: string,
  config: Pick<NotifyConfig, 'deviceLabel' | 'prefix' | 'summaryLanguage'>
): string {
  const prefix = sanitizeSpokenFragment(config.prefix, 16)
  const cleanedBody = body.trim()
  if (!prefix) return cleanedBody
  if (cleanedBody.startsWith(prefix)) return cleanedBody
  return config.summaryLanguage === 'en' ? `${prefix}: ${cleanedBody}` : `${prefix}，${cleanedBody}`
}

export function decideAnnouncement(
  event: AgentStatusEvent,
  tracker: PaneTracker | undefined,
  config: NotifyConfig,
  workspaceName: string | undefined,
  nowMs: number = event.receivedAt || Date.now()
): { decision: AnnouncementDecision; nextTracker: PaneTracker } {
  const prev = tracker ?? {}
  const effectiveState = event.mainAgent?.state ?? event.state
  const outcome = event.mainAgent?.outcome
  const lang = config.summaryLanguage
  const label = buildTaskLabel(workspaceName, event.title, lang)
  const device = sanitizeSpokenFragment(config.deviceLabel, 12)
  const subject =
    lang === 'en'
      ? device
        ? `${label} on ${device}`
        : label
      : device
        ? `${device}的${label}`
        : label

  if (effectiveState === 'working') {
    return {
      decision: {
        shouldAnnounce: false,
        reason: 'working',
        effectiveState,
        outcome,
        projectLabel: label
      },
      nextTracker: {
        ...prev,
        lastState: 'working',
        workingStartedAt:
          prev.lastState === 'working' && prev.workingStartedAt !== undefined
            ? prev.workingStartedAt
            : event.mainAgent?.stateStartedAt ?? nowMs
      }
    }
  }

  const nextTracker: PaneTracker = {
    ...prev,
    lastState: effectiveState
  }

  const skip = (reason: string, clearWorking = false) => ({
    decision: {
      shouldAnnounce: false,
      reason,
      effectiveState,
      outcome,
      projectLabel: label
    },
    nextTracker: clearWorking ? { ...nextTracker, workingStartedAt: undefined } : nextTracker
  })

  if (!config.enabled) return skip('disabled')
  if (isWithinQuietHours(config.quietHours, new Date(nowMs))) return skip('quiet_hours')
  if (prev.lastState === effectiveState) return skip('duplicate_state')

  if (
    prev.lastAnnouncedAt !== undefined &&
    prev.lastAnnouncedState === effectiveState &&
    config.cooldownSeconds > 0 &&
    nowMs - prev.lastAnnouncedAt < config.cooldownSeconds * 1000
  ) {
    return skip('cooldown')
  }

  if (effectiveState === 'blocked' || effectiveState === 'waiting') {
    if (!config.announceWaiting) return skip('waiting_disabled')
    const rawMsg =
      lang === 'en' ? `${subject} is waiting for your input.` : `${subject}正在等你确认。`
    const fallbackMessage = formatWithDeviceAndPrefix(rawMsg, config)
    return {
      decision: {
        shouldAnnounce: true,
        reason: effectiveState,
        effectiveState,
        outcome,
        projectLabel: label,
        fallbackMessage
      },
      nextTracker: {
        ...nextTracker,
        lastAnnouncedAt: nowMs,
        lastAnnouncedState: effectiveState
      }
    }
  }

  if (
    outcome === 'cancellation' ||
    outcome === 'interruption' ||
    outcome === 'superseded'
  ) {
    return skip(`ignored_outcome_${outcome}`, true)
  }

  if (outcome === 'failure') {
    if (!config.announceFailures) return skip('failures_disabled', true)
    const rawMsg =
      lang === 'en' ? `${subject} failed. Please check the session.` : `${subject}执行失败，请查看。`
    const fallbackMessage = formatWithDeviceAndPrefix(rawMsg, config)
    return {
      decision: {
        shouldAnnounce: true,
        reason: 'done_failure',
        effectiveState,
        outcome,
        projectLabel: label,
        fallbackMessage
      },
      nextTracker: {
        ...nextTracker,
        workingStartedAt: undefined,
        lastAnnouncedAt: nowMs,
        lastAnnouncedState: 'done'
      }
    }
  }

  if (!config.announceDone) return skip('done_disabled', true)

  if (
    config.minWorkingSeconds > 0 &&
    prev.workingStartedAt !== undefined &&
    nowMs >= prev.workingStartedAt &&
    nowMs - prev.workingStartedAt < config.minWorkingSeconds * 1000
  ) {
    return skip('too_short', true)
  }

  const rawMsg = lang === 'en' ? `${subject} has finished.` : `${subject}已完成。`
  const fallbackMessage = formatWithDeviceAndPrefix(rawMsg, config)
  return {
    decision: {
      shouldAnnounce: true,
      reason: 'done',
      effectiveState,
      outcome,
      projectLabel: label,
      fallbackMessage
    },
    nextTracker: {
      ...nextTracker,
      workingStartedAt: undefined,
      lastAnnouncedAt: nowMs,
      lastAnnouncedState: 'done'
    }
  }
}
