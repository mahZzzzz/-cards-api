import type { ApiClient, ApiOperationResponse } from './client'

export type HealthResponse = ApiOperationResponse<'health_check_health_get', 200>

/**
 * GET /health using the generated OpenAPI contract.
 *
 * The health endpoint is public like the legacy `fetch(`${API_URL}/health`)`
 * check: it never attaches a bearer token, and an unexpected 401 cannot trigger
 * the centralized expired-session handler or interfere with authenticated work.
 */
export function getHealth(
  client: ApiClient,
  options?: { signal?: AbortSignal },
): Promise<HealthResponse> {
  return client.request<HealthResponse>('/health', {
    signal: options?.signal,
    skipAuth: true,
    suppressUnauthorizedHandler: true,
  })
}
