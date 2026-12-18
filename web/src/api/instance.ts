import { createApiClient, type ApiClientOptions } from './client'
import { apiBaseUrl } from '../config/api'
import { useAuthStore } from '../stores/auth'

function activeAuthStore() {
  try {
    return useAuthStore()
  } catch {
    // The shared client can be imported before a Pinia instance is active
    // (for example in unit tests); requests then simply carry no token.
    return null
  }
}

export interface AppApiClientOptions {
  baseUrl?: string
  fetchImpl?: typeof fetch
  getAccessToken?: ApiClientOptions['getAccessToken']
  onUnauthorized?: ApiClientOptions['onUnauthorized']
}

/**
 * Create a transport bound to the single Pinia auth store. Bearer tokens are
 * read only from the store, and 401 responses are routed through its central
 * handler while 403 responses stay ordinary permission errors.
 */
export function createAppApiClient(options: AppApiClientOptions = {}) {
  const getAccessToken =
    options.getAccessToken ??
    (() => {
      const authStore = activeAuthStore()
      return authStore?.token ?? null
    })

  const onUnauthorized =
    options.onUnauthorized ??
    ((_error, context) => {
      activeAuthStore()?.handleUnauthorized(context.token)
    })

  return createApiClient({
    baseUrl: options.baseUrl ?? apiBaseUrl,
    fetchImpl: options.fetchImpl,
    getAccessToken,
    onUnauthorized,
  })
}

/** Shared typed transport for Vue feature slices. */
export const apiClient = createAppApiClient()
