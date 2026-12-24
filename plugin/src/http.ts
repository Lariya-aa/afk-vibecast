import * as http from 'node:http'
import * as https from 'node:https'

export interface HttpPostResponse {
  ok: boolean
  status: number
  body: string
}

export type HttpPostLike = (
  url: string,
  opts: {
    headers?: Record<string, string>
    body: string
    timeoutMs?: number
  }
) => Promise<HttpPostResponse>

/**
 * Direct HTTP(S) POST using Node's native http/https modules so local LAN /
 * loopback requests (e.g. 127.0.0.1, homeassistant.local) never route through
 * system HTTP_PROXY environment variables.
 */
export const directHttpPost: HttpPostLike = (url, opts) =>
  new Promise((resolve, reject) => {
    let parsed: URL
    try {
      parsed = new URL(url)
    } catch (err) {
      reject(err instanceof Error ? err : new Error(String(err)))
      return
    }

    const isHttps = parsed.protocol === 'https:'
    const transport = isHttps ? https : http
    const payload = opts.body
    const headers: Record<string, string | number> = {
      'Content-Type': 'application/json; charset=utf-8',
      'Content-Length': new TextEncoder().encode(payload).byteLength,
      ...(opts.headers ?? {})
    }

    const req = transport.request(
      {
        protocol: parsed.protocol,
        hostname: parsed.hostname,
        port: parsed.port || (isHttps ? 443 : 80),
        path: `${parsed.pathname}${parsed.search}`,
        method: 'POST',
        headers,
        timeout: opts.timeoutMs ?? 8000
      },
      (res) => {
        res.setEncoding('utf8')
        let data = ''
        res.on('data', (chunk) => {
          data += chunk
        })
        res.on('end', () => {
          const status = res.statusCode ?? 0
          resolve({
            ok: status >= 200 && status < 300,
            status,
            body: data
          })
        })
      }
    )

    req.on('timeout', () => {
      req.destroy(new Error(`HTTP timeout after ${opts.timeoutMs ?? 8000}ms`))
    })
    req.on('error', (err) => {
      reject(err)
    })

    req.write(payload)
    req.end()
  })
