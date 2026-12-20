import type { ApiClient } from '../api/client'
import { getHealth } from '../api/health'

export type ApiHealthState = 'checking' | 'online' | 'offline'

export const API_HEALTH_CHECKING_MESSAGE = 'Checking API connection...'
export const API_HEALTH_ONLINE_MESSAGE = '\u25cf API Online'
export const API_HEALTH_OFFLINE_MESSAGE = '\u25cf API Offline'

export function apiHealthMessage(state: ApiHealthState): string {
  if (state === 'online') {
    return API_HEALTH_ONLINE_MESSAGE
  }

  if (state === 'offline') {
    return API_HEALTH_OFFLINE_MESSAGE
  }

  return API_HEALTH_CHECKING_MESSAGE
}

/** Match the legacy check: only a JSON object with `status: "ok"` is online. */
export function isHealthyResponse(payload: unknown): boolean {
  return (
    typeof payload === 'object' &&
    payload !== null &&
    (payload as { status?: unknown }).status === 'ok'
  )
}

/**
 * Check API health without throwing. Any transport failure, HTTP error or
 * unexpected payload becomes the visible Offline state only; raw server or
 * exception text is never surfaced or logged by the UI.
 */
export async function checkApiHealth(
  client: ApiClient,
): Promise<Exclude<ApiHealthState, 'checking'>> {
  try {
    const response = await getHealth(client)
    return isHealthyResponse(response) ? 'online' : 'offline'
  } catch {
    return 'offline'
  }
}
