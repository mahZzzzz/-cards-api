import type { operations, paths, components } from './schema'

export type ApiPaths = paths
export type ApiSchemas = components['schemas']
export type ApiOperationName = keyof operations
export type ApiOperation<Name extends ApiOperationName> = operations[Name]

export type ApiOperationQuery<Name extends ApiOperationName> =
  operations[Name]['parameters']['query']

export type ApiOperationRequestBody<Name extends ApiOperationName> =
  operations[Name] extends {
    requestBody: { content: { 'application/json': infer Body } }
  }
    ? Body
    : never

export type ApiOperationResponse<
  Name extends ApiOperationName,
  Status extends keyof operations[Name]['responses'],
> = operations[Name]['responses'][Status] extends {
  content: { 'application/json': infer Body }
}
  ? Body
  : void

export type ApiQueryValue = string | number | boolean | null | undefined

export interface ApiUnauthorizedContext {
  /** Bearer token that was attached to the failed request, if any. */
  readonly token: string | null
}

export interface ApiClientOptions {
  /** Base URL without a trailing slash. An empty string targets the same origin. */
  baseUrl: string
  /** Optional fetch implementation for tests or custom transports. */
  fetchImpl?: typeof fetch
  /**
   * Optional bearer-token provider owned by the caller. The client never
   * reads or writes browser storage.
   */
  getAccessToken?: () => string | null | undefined
  /**
   * Centralized 401 hook. It receives the token that was presented on the
   * failed request so callers can ignore stale responses from an earlier
   * session. 403 responses never invoke this hook.
   */
  onUnauthorized?: (
    error: ApiError,
    context: ApiUnauthorizedContext,
  ) => void
}

export interface ApiRequestOptions {
  method?: string
  body?: unknown
  query?: Record<string, ApiQueryValue>
  headers?: Record<string, string>
  signal?: AbortSignal
  /**
   * Credential exchanges such as `POST /auth/login` must not inherit an
   * existing bearer token.
   */
  skipAuth?: boolean
  /**
   * A login 401 means bad credentials, not an expired session, so it must
   * never trigger the centralized logout handler.
   */
  suppressUnauthorizedHandler?: boolean
}

export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown
  readonly payload: unknown

  constructor(status: number, payload: unknown) {
    const detail =
      typeof payload === 'object' && payload !== null && 'detail' in payload
        ? (payload as { detail?: unknown }).detail
        : undefined
    const message =
      typeof detail === 'string'
        ? detail
        : `Request failed with status ${status}`

    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
    this.payload = payload
  }
}

/**
 * A transport failure has no definitive application response: the request may
 * have reached the server and committed even though the browser lost the
 * response. Non-ApiError exceptions cover dropped sockets/network failures,
 * and proxy/gateway timeout statuses (408/502/503/504) can be produced when an
 * upstream response is lost after processing. Other ApiError responses
 * (validation, permission, conflict or ordinary server failures) remain
 * definitive server rejections.
 */
export function isAmbiguousTransportFailure(error: unknown): boolean {
  if (!(error instanceof ApiError)) {
    return true
  }

  return [408, 502, 503, 504].includes(error.status)
}

function normalizeBaseUrl(baseUrl: string): string {
  return baseUrl.trim().replace(/\/+$/, '')
}

function buildUrl(
  baseUrl: string,
  path: string,
  query?: Record<string, ApiQueryValue>,
): string {
  const normalizedPath = path.startsWith('/') ? path : `/${path}`
  const url = `${baseUrl}${normalizedPath}`

  if (!query) {
    return url
  }

  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== null) {
      params.append(key, String(value))
    }
  }

  const queryString = params.toString()
  if (!queryString) {
    return url
  }

  return `${url}${url.includes('?') ? '&' : '?'}${queryString}`
}

function isJsonBody(body: unknown): boolean {
  if (body === undefined || body === null) {
    return false
  }

  return !(
    typeof body === 'string' ||
    body instanceof FormData ||
    body instanceof Blob ||
    body instanceof URLSearchParams ||
    body instanceof ArrayBuffer
  )
}

function hasHeader(headers: Record<string, string>, name: string): boolean {
  const target = name.toLowerCase()
  return Object.keys(headers).some((key) => key.toLowerCase() === target)
}

export function createApiClient(options: ApiClientOptions) {
  const baseUrl = normalizeBaseUrl(options.baseUrl)

  async function request<TResponse>(
    path: string,
    requestOptions: ApiRequestOptions = {},
  ): Promise<TResponse> {
    const headers: Record<string, string> = { ...requestOptions.headers }
    const token = requestOptions.skipAuth
      ? null
      : (options.getAccessToken?.() ?? null)
    const fetchImpl = options.fetchImpl ?? globalThis.fetch

    if (token && !hasHeader(headers, 'Authorization')) {
      headers.Authorization = `Bearer ${token}`
    }

    let body: BodyInit | undefined
    if (isJsonBody(requestOptions.body)) {
      body = JSON.stringify(requestOptions.body)
      if (!hasHeader(headers, 'Content-Type')) {
        headers['Content-Type'] = 'application/json'
      }
    } else if (requestOptions.body !== undefined && requestOptions.body !== null) {
      body = requestOptions.body as BodyInit
    }

    const response = await fetchImpl(
      buildUrl(baseUrl, path, requestOptions.query),
      {
        method: requestOptions.method ?? 'GET',
        headers,
        body,
        signal: requestOptions.signal,
      },
    )

    const text = await response.text()
    let payload: unknown = undefined

    if (text.length > 0) {
      const contentType = response.headers.get('content-type') ?? ''
      if (contentType.toLowerCase().includes('json')) {
        try {
          payload = JSON.parse(text) as unknown
        } catch {
          payload = text
        }
      } else {
        payload = text
      }
    }

    if (!response.ok) {
      const error = new ApiError(response.status, payload)

      if (
        response.status === 401 &&
        !requestOptions.suppressUnauthorizedHandler
      ) {
        options.onUnauthorized?.(error, { token })
      }

      throw error
    }

    return payload as TResponse
  }

  return { request }
}

export type ApiClient = ReturnType<typeof createApiClient>
