export const API_BASE_URL_ENV_VAR = 'VITE_CARDS_API_BASE_URL'

/**
 * An empty base URL targets the origin that served the Vue bundle. Production
 * deployments use the same-origin reverse proxy by default instead of a
 * browser-reachable localhost API address.
 */
export const SAME_ORIGIN_API_BASE_URL = ''
export const DEFAULT_PRODUCTION_API_BASE_URL = SAME_ORIGIN_API_BASE_URL

function invalidConfiguration(reason: string): never {
  throw new Error(`Invalid ${API_BASE_URL_ENV_VAR}: ${reason}`)
}

function isLoopbackHostname(hostname: string): boolean {
  const normalized = hostname
    .toLowerCase()
    .replace(/^\[|\]$/g, '')
    .replace(/\.$/, '')

  if (normalized === 'localhost' || normalized.endsWith('.localhost')) {
    return true
  }

  if (
    normalized === '::1' ||
    normalized === '0:0:0:0:0:0:0:1' ||
    normalized === '::ffff:127.0.0.1' ||
    normalized === '0.0.0.0'
  ) {
    return true
  }

  return /^127(?:\.\d{1,3}){3}$/.test(normalized)
}

export function resolveApiBaseUrl(
  configured: string | undefined,
  isDevelopment: boolean,
): string {
  const trimmed = configured?.trim() ?? ''
  if (!trimmed) {
    return SAME_ORIGIN_API_BASE_URL
  }

  if (trimmed.startsWith('/')) {
    if (trimmed.startsWith('//')) {
      invalidConfiguration('protocol-relative URLs are not allowed')
    }
    if (/[?#\\\s]/.test(trimmed)) {
      invalidConfiguration(
        'same-origin paths must not contain queries, fragments, whitespace or backslashes',
      )
    }

    const normalized = trimmed.replace(/\/+$/, '')
    return normalized || SAME_ORIGIN_API_BASE_URL
  }

  let url: URL
  try {
    url = new URL(trimmed)
  } catch {
    invalidConfiguration(
      'expected a root-relative path or an absolute http(s) URL',
    )
  }

  if (url.protocol !== 'https:' && url.protocol !== 'http:') {
    invalidConfiguration('only http(s) URLs are supported')
  }
  if (url.username || url.password) {
    invalidConfiguration('embedded credentials are not allowed')
  }
  if (url.search || url.hash) {
    invalidConfiguration('query strings and fragments are not allowed')
  }

  if (!isDevelopment) {
    if (url.protocol !== 'https:') {
      invalidConfiguration('production builds require an https:// API URL')
    }
    if (isLoopbackHostname(url.hostname)) {
      invalidConfiguration(
        'production builds must not use a localhost or loopback API URL',
      )
    }
  }

  return trimmed.replace(/\/+$/, '')
}
