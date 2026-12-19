import type {
  ApiClient,
  ApiOperationRequestBody,
  ApiOperationResponse,
} from './client'

export type LoginRequest = ApiOperationRequestBody<'login_auth_login_post'>
export type LoginResponse = ApiOperationResponse<
  'login_auth_login_post',
  200
>
export type MeResponse = ApiOperationResponse<'me_auth_me_get', 200>
export type LogoutResponse = ApiOperationResponse<
  'logout_auth_logout_post',
  204
>

/** GET /auth/me using the generated OpenAPI contract. */
export function getCurrentUser(
  client: ApiClient,
  options?: { signal?: AbortSignal },
): Promise<MeResponse> {
  return client.request<MeResponse>('/auth/me', { signal: options?.signal })
}

/**
 * POST /auth/login using the generated OpenAPI contract. Matches the legacy
 * credential exchange: no bearer token is attached and a 401 is an ordinary
 * invalid-credentials error rather than an expired session.
 */
export function login(
  client: ApiClient,
  credentials: LoginRequest,
): Promise<LoginResponse> {
  return client.request<LoginResponse>('/auth/login', {
    method: 'POST',
    body: credentials,
    skipAuth: true,
    suppressUnauthorizedHandler: true,
  })
}

/**
 * POST /auth/logout using the generated OpenAPI contract. An explicit token
 * lets the auth store send the captured old bearer token after local state
 * (and the shared token provider) has already been cleared, without touching a
 * newer session. A logout 401 never drives the centralized expiry handler.
 */
export function logout(
  client: ApiClient,
  token?: string | null,
): Promise<LogoutResponse> {
  return client.request<LogoutResponse>('/auth/logout', {
    method: 'POST',
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    suppressUnauthorizedHandler: true,
  })
}
