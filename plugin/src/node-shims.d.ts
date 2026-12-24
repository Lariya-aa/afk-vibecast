declare module 'node:fs/promises' {
  export function readFile(path: string, encoding: 'utf8'): Promise<string>
}

declare module 'node:os' {
  export function homedir(): string
}

declare module 'node:path' {
  export function join(...paths: string[]): string
}

declare module 'node:child_process' {
  export interface ExecFileOptions {
    timeout?: number
    maxBuffer?: number
    encoding?: 'utf8'
  }
  export function execFile(
    file: string,
    args: readonly string[],
    options: ExecFileOptions,
    callback: (error: Error | null, stdout: string, stderr: string) => void
  ): void
}

declare module 'node:http' {
  export interface IncomingMessageLike {
    statusCode?: number
    setEncoding(encoding: 'utf8'): void
    on(event: 'data', listener: (chunk: string) => void): void
    on(event: 'end', listener: () => void): void
  }
  export interface ClientRequestLike {
    on(event: 'error', listener: (err: Error) => void): void
    on(event: 'timeout', listener: () => void): void
    write(data: string): void
    end(): void
    destroy(err?: Error): void
  }
  export interface RequestOptionsLike {
    protocol?: string
    hostname?: string
    port?: string | number
    path?: string
    method?: string
    headers?: Record<string, string | number>
    timeout?: number
  }
  export function request(
    options: RequestOptionsLike,
    callback: (res: IncomingMessageLike) => void
  ): ClientRequestLike
}

declare module 'node:https' {
  import type { ClientRequestLike, IncomingMessageLike, RequestOptionsLike } from 'node:http'
  export function request(
    options: RequestOptionsLike,
    callback: (res: IncomingMessageLike) => void
  ): ClientRequestLike
}
