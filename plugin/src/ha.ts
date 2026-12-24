import { readFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { directHttpPost, type HttpPostLike } from './http'

export interface HaCredentials {
  url: string
  token: string
  entityId: string
}

export interface SpeakResult {
  ok: boolean
  status?: number
  error?: string
}

export type ReadEnvFileLike = (filePath: string) => Promise<string>

export function expandHomePath(rawPath: string): string {
  if (rawPath === '~') return homedir()
  if (rawPath.startsWith('~/')) return join(homedir(), rawPath.slice(2))
  return rawPath
}

export function parseEnvContent(content: string): Record<string, string> {
  const result: Record<string, string> = {}
  for (const line of content.split(/\r?\n/)) {
    const trimmed = line.trim()
    if (!trimmed || trimmed.startsWith('#')) continue
    const eq = trimmed.indexOf('=')
    if (eq <= 0) continue
    const key = trimmed.slice(0, eq).trim()
    let val = trimmed.slice(eq + 1).trim()
    if (
      (val.startsWith('"') && val.endsWith('"')) ||
      (val.startsWith("'") && val.endsWith("'"))
    ) {
      val = val.slice(1, -1)
    }
    result[key] = val
  }
  return result
}

export async function loadHaCredentials(
  opts: {
    haUrl: string
    entityId: string
    tokenFilePath: string
  },
  readEnvFile: ReadEnvFileLike = (p) => readFile(p, 'utf8')
): Promise<HaCredentials> {
  const expanded = expandHomePath(opts.tokenFilePath)
  let parsed: Record<string, string> = {}
  try {
    const content = await readEnvFile(expanded)
    parsed = parseEnvContent(content)
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err)
    throw new Error(`Could not read HA credentials file ${opts.tokenFilePath}: ${detail}`)
  }

  const token = parsed.HASS_TOKEN?.trim() || ''
  if (!token) {
    throw new Error(`Missing HASS_TOKEN in ${opts.tokenFilePath}`)
  }

  const url = (opts.haUrl || parsed.HASS_URL || '').trim().replace(/\/+$/, '')
  if (!url) {
    throw new Error(`Missing HASS_URL in plugin settings or ${opts.tokenFilePath}`)
  }

  const entityId = (
    opts.entityId ||
    parsed.SPEAKER_ENTITY_ID ||
    parsed.XIAOAI_ENTITY_ID ||
    ''
  ).trim()
  if (!entityId) {
    throw new Error(`Missing SPEAKER_ENTITY_ID in plugin settings or ${opts.tokenFilePath}`)
  }

  return { url, token, entityId }
}

export async function speakViaHomeAssistant(
  creds: HaCredentials,
  message: string,
  opts: {
    timeoutMs?: number
    httpPost?: HttpPostLike
  } = {}
): Promise<SpeakResult> {
  const httpPost = opts.httpPost ?? directHttpPost
  const timeoutMs = opts.timeoutMs ?? 8000

  try {
    const endpoint = `${creds.url}/api/services/notify/send_message`
    const res = await httpPost(endpoint, {
      headers: {
        Authorization: `Bearer ${creds.token}`,
        'Content-Type': 'application/json; charset=utf-8'
      },
      body: JSON.stringify({
        entity_id: creds.entityId,
        message
      }),
      timeoutMs
    })
    if (!res.ok) {
      return {
        ok: false,
        status: res.status,
        error: `HTTP ${res.status}${res.body ? `: ${res.body.slice(0, 120)}` : ''}`
      }
    }
    return { ok: true, status: res.status }
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err)
    return { ok: false, error: detail }
  }
}
