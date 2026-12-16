export const DEFAULT_PRODUCTION_API_BASE_URL = 'http://127.0.0.1:8000'

export function resolveApiBaseUrl(
  configured: string | undefined,
  isDevelopment: boolean,
): string {
  const trimmed = configured?.trim()
  if (trimmed) {
    return trimmed.replace(/\/+$/, '')
  }

  // Development uses the Vite same-origin proxy, so the base URL stays empty.
  return isDevelopment ? '' : DEFAULT_PRODUCTION_API_BASE_URL
}

export const apiBaseUrl = resolveApiBaseUrl(
  import.meta.env.VITE_CARDS_API_BASE_URL,
  import.meta.env.DEV,
)
