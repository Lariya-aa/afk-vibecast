import { execFile } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import type { AgentStatusEvent } from './format'
import { expandHomePath, parseEnvContent, type ReadEnvFileLike } from './ha'
import { directHttpPost, type HttpPostLike } from './http'

/**
 * Concise spoken summary prompts:
 * - First character is content (zero meta-chatter)
 * - 1-2 short spoken sentences suitable for smart speakers
 * - Zero Markdown, zero file paths/URLs/UUIDs, zero fabrication
 */
export const EXIT_SUMMARY_PROMPT_ZH = `# Role
你是语音播报摘要专家。将 AI Agent 的最终回复提炼为适合智能音箱朗读的 1~2 句中文口语播报稿。

# 边界与格式规则（严格遵守）
1. 只输出播报正文，第一个字就是成品的第一个字。禁止出现“好的”“总结如下”“以下是结果”“本次任务”等任何套话、前言或引号包裹。
2. 必须为纯中文口语，严格控制在 1~2 句话、总长度 35~85 字以内（约 10~20 秒听完）。
3. 严禁任何 Markdown 标记（**、##、\`\`\`、表格竖线、项目符号）、长文件路径、URL 或随机 ID；常见技术词保留自然读法（如 Codex、Docker、GitHub、CI）。
4. 绝不编造原文未出现的结论、数字或状态。

# 播报结构
- 开头先点明来源设备与项目（如“Desktop的my-app”或“Laptop的api-server”）。
- 当 state=done（成功）：直接说核心结果与最关键的数据或产出，有下一步待确认项时顺带提半句。
- 当 state=done（失败）：直说失败原因和卡点。
- 当 state=blocked 或 waiting：直说 Agent 当前卡在哪个具体问题或权限上等你确认。`

export const EXIT_SUMMARY_PROMPT_EN = `# Role
You turn an AI coding agent's final reply into a crisp 1-2 sentence spoken update for a smart speaker.

# Strict Format Rules
1. Output only the spoken text starting from the very first word. Never include preambles like "Sure", "Here is the summary", or surrounding quotes.
2. Keep it natural, conversational English: 1-2 sentences, 15-40 words max.
3. Never output Markdown syntax, code fences, file paths, URLs, or UUIDs.
4. Never fabricate results, numbers, or states not present in the source reply.

# Structure
- Lead with the machine and project (e.g. "Desktop my-app finished...").
- If done (success): state the main outcome and whether a follow-up decision is waiting.
- If done (failure): state what failed and why.
- If blocked or waiting: state the exact question or approval the agent is waiting on.`

export interface LlmConfig {
  apiUrl: string
  apiKey: string
  model: string
  reasoningEffort: string
  extraHeaders: Record<string, string>
}

export type ReadAssistantReplyLike = (
  orcaCliPath: string,
  sessionId: string
) => Promise<string | null>

export async function loadLlmConfig(
  opts: {
    llmEnvPath: string
    llmApiUrl: string
    summaryModel: string
  },
  readEnvFile: ReadEnvFileLike = (p) => readFile(p, 'utf8')
): Promise<LlmConfig> {
  let parsed: Record<string, string> = {}
  if (opts.llmEnvPath) {
    try {
      const content = await readEnvFile(expandHomePath(opts.llmEnvPath))
      parsed = parseEnvContent(content)
    } catch {
      // Allow settings-only setup when llm.env does not exist
    }
  }

  let apiUrl = (opts.llmApiUrl || parsed.LLM_API_URL || '').trim()
  if (apiUrl && !apiUrl.replace(/\/+$/, '').endsWith('/chat/completions') && apiUrl.replace(/\/+$/, '').endsWith('/v1')) {
    apiUrl = `${apiUrl.replace(/\/+$/, '')}/chat/completions`
  }

  const apiKey = (parsed.LLM_API_KEY || '').trim()
  const model = (opts.summaryModel || parsed.LLM_MODEL || '').trim()
  const reasoningEffort = (parsed.LLM_REASONING_EFFORT || '').trim()

  let extraHeaders: Record<string, string> = {}
  const rawHeaders = (parsed.LLM_EXTRA_HEADERS_JSON || '').trim()
  if (rawHeaders) {
    try {
      const decoded = JSON.parse(rawHeaders) as unknown
      if (decoded && typeof decoded === 'object' && !Array.isArray(decoded)) {
        extraHeaders = Object.fromEntries(
          Object.entries(decoded as Record<string, unknown>).map(([k, v]) => [k, String(v)])
        )
      }
    } catch {
      extraHeaders = {}
    }
  }

  return { apiUrl, apiKey, model, reasoningEffort, extraHeaders }
}

export function extractOrcaSessionId(
  event: Pick<AgentStatusEvent, 'paneKey' | 'sessionId'>
): string | null {
  const paneMatch = /^structured-agent-session-([0-9a-f-]{36})(?::|$)/i.exec(event.paneKey || '')
  if (paneMatch) {
    return `orca_session_id:${paneMatch[1]}`
  }
  const raw = event.sessionId?.trim()
  if (!raw) return null
  return raw.startsWith('orca_session_id:') ? raw : `orca_session_id:${raw}`
}

export function extractLatestAssistantText(rawJson: string): string | null {
  let parsed: unknown
  try {
    parsed = JSON.parse(rawJson)
  } catch {
    return null
  }
  if (!parsed || typeof parsed !== 'object') return null
  const result = (parsed as { result?: unknown }).result
  if (!result || typeof result !== 'object') return null
  const entries = (result as { entries?: unknown }).entries
  if (!Array.isArray(entries)) return null

  for (let i = entries.length - 1; i >= 0; i -= 1) {
    const entry = entries[i]
    if (!entry || typeof entry !== 'object') continue
    const rec = entry as { kind?: unknown; role?: unknown; text?: unknown }
    if (rec.kind === 'message' && rec.role === 'assistant' && typeof rec.text === 'string') {
      const text = rec.text.trim()
      if (text) return text
    }
  }
  return null
}

export function defaultReadAssistantReply(
  orcaCliPath: string,
  sessionId: string
): Promise<string | null> {
  return new Promise((resolve) => {
    execFile(
      orcaCliPath,
      ['agent', 'read', sessionId, '--limit', '6', '--json'],
      { timeout: 5000, maxBuffer: 512 * 1024, encoding: 'utf8' },
      (err, stdout) => {
        if (err || !stdout) {
          resolve(null)
          return
        }
        resolve(extractLatestAssistantText(stdout))
      }
    )
  })
}

export function clipReplyForSummary(text: string, maxChars = 2800): string {
  const normalized = text.trim()
  if (normalized.length <= maxChars) return normalized
  const head = normalized.slice(0, 1900)
  const tail = normalized.slice(-800)
  return `${head}\n...\n${tail}`
}

export function cleanSpokenSummary(raw: string, lang: 'zh' | 'en' = 'zh'): string {
  const maxChars = lang === 'en' ? 240 : 115
  let text = raw
    .replace(/<think>[\s\S]*?<\/think>/gi, ' ')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/https?:\/\/\S+/g, '')
    .replace(/[*#`_~|>[\]]+/g, '')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(
      /^(?:好的[，,。!！\s]*|总结如下[：:\s]*|以下是(?:结果|摘要|播报)[：:\s]*|Sure[,:!\s]+|Here(?:'s| is) the summary[:\s]+)/i,
      ''
    )
    .replace(/^["'“”‘’]+|["'“”‘’]+$/g, '')
    .trim()

  if (text.length > maxChars) {
    text = `${text.slice(0, maxChars - 1)}${lang === 'en' ? '.' : '。'}`
  }
  return text
}

export async function summarizeReplyViaLlm(
  params: {
    llm: LlmConfig
    language: 'zh' | 'en'
    deviceLabel: string
    projectLabel: string
    state: string
    outcome?: string
    assistantText: string
    timeoutMs?: number
  },
  httpPost: HttpPostLike = directHttpPost
): Promise<{ ok: true; summary: string } | { ok: false; error: string }> {
  if (!params.llm.apiUrl || !params.llm.model) {
    return { ok: false, error: 'LLM_API_URL or LLM_MODEL is not configured' }
  }

  const systemPrompt =
    params.language === 'en' ? EXIT_SUMMARY_PROMPT_EN : EXIT_SUMMARY_PROMPT_ZH
  const userContent = [
    `Device: ${params.deviceLabel}`,
    `Project/Task: ${params.projectLabel}`,
    `State: ${params.state}${params.outcome ? ` (${params.outcome})` : ''}`,
    '--- Latest Agent Reply ---',
    clipReplyForSummary(params.assistantText)
  ].join('\n')

  const headers: Record<string, string> = {
    'Content-Type': 'application/json; charset=utf-8',
    ...params.llm.extraHeaders
  }
  if (params.llm.apiKey) {
    headers.Authorization = `Bearer ${params.llm.apiKey}`
  }

  const bodyObj: Record<string, unknown> = {
    model: params.llm.model,
    messages: [
      { role: 'system', content: systemPrompt },
      { role: 'user', content: userContent }
    ],
    temperature: 0.2,
    max_tokens: 1200
  }
  if (params.llm.reasoningEffort) {
    bodyObj.reasoning_effort = params.llm.reasoningEffort
  }

  try {
    const res = await httpPost(params.llm.apiUrl, {
      headers,
      body: JSON.stringify(bodyObj),
      timeoutMs: params.timeoutMs ?? 12000
    })

    if (!res.ok) {
      return { ok: false, error: `LLM HTTP ${res.status}: ${res.body.slice(0, 120)}` }
    }

    const parsed = JSON.parse(res.body) as {
      choices?: { message?: { content?: string } }[]
    }
    const rawContent = parsed.choices?.[0]?.message?.content ?? ''
    const summary = cleanSpokenSummary(rawContent, params.language)
    if (!summary) {
      return { ok: false, error: 'LLM returned empty summary' }
    }
    return { ok: true, summary }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) }
  }
}
