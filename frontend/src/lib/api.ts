// 统一 API 请求封装（所有页面复用；错误响应格式固定为 {"code","message"}，见 docs/CONTRACT.md §1.3）
export class ApiError extends Error {
  code: string
  status: number
  constructor(code: string, message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = status
  }
}

async function parseError(resp: Response): Promise<ApiError> {
  let code = `HTTP_${resp.status}`
  let message = `请求失败（HTTP ${resp.status}）`
  try {
    const data = await resp.json()
    if (data && typeof data === 'object') {
      if (typeof data.code === 'string') code = data.code
      if (typeof data.message === 'string') message = data.message
    }
  } catch {
    /* 非 JSON 响应，保留默认错误信息 */
  }
  return new ApiError(code, message, resp.status)
}

export async function request<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {})
  if (options.body && !(options.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  let resp: Response
  try {
    resp = await fetch(path, { ...options, headers })
  } catch (e) {
    throw new ApiError('NETWORK_ERROR', '无法连接后端服务（请确认端口 8790 已启动）', 0)
  }
  if (!resp.ok) throw await parseError(resp)
  if (resp.status === 204) return undefined as T
  const text = await resp.text()
  if (!text) return undefined as T
  return JSON.parse(text) as T
}

export function getJson<T = any>(path: string): Promise<T> {
  return request<T>(path)
}

export function postJson<T = any>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })
}

export function putJson<T = any>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, { method: 'PUT', body: body === undefined ? undefined : JSON.stringify(body) })
}

export function delJson<T = any>(path: string): Promise<T> {
  return request<T>(path, { method: 'DELETE' })
}

export function uploadFile<T = any>(path: string, form: FormData): Promise<T> {
  return request<T>(path, { method: 'POST', body: form })
}

/** 拼接查询串：跳过 undefined / null / 空字符串；自动 encodeURIComponent */
export function buildQuery(params: Record<string, string | number | boolean | undefined | null>): string {
  const parts: string[] = []
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '') continue
    parts.push(`${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
  }
  return parts.length ? `?${parts.join('&')}` : ''
}

/** 把 catch 到的异常转成可展示的中文消息 */
export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.message
  if (e instanceof Error) return e.message
  return String(e)
}
