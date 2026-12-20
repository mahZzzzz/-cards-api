import { resolveApiBaseUrl } from './apiBaseUrl'

export {
  API_BASE_URL_ENV_VAR,
  DEFAULT_PRODUCTION_API_BASE_URL,
  SAME_ORIGIN_API_BASE_URL,
  resolveApiBaseUrl,
} from './apiBaseUrl'

export const apiBaseUrl = resolveApiBaseUrl(
  import.meta.env.VITE_CARDS_API_BASE_URL,
  import.meta.env.DEV,
)
