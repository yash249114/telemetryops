export type Severity = 'debug' | 'info' | 'warning' | 'error' | 'fatal'
export type Context = Record<string, unknown>

export interface Options {
  /** From POST /v1/projects/{id}/keys */
  dsn: string
  environment?: string
  release?: string
  /** Milliseconds between batches. Default 2000. */
  flushInterval?: number
}

export function init(options: Options): void
export function captureException(error: unknown, context?: Context, severity?: Severity): void
export function captureMessage(message: string, severity?: Severity, context?: Context): void
export function expressErrorHandler(): (err: any, req: any, res: any, next: (err?: any) => void) => void
export function flush(timeout?: number): Promise<boolean>
