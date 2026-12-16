import { createApiClient } from './client'
import { apiBaseUrl } from '../config/api'

/**
 * Shared typed transport for Vue feature slices.
 *
 * Authentication is not migrated in this batch, so no `getAccessToken` provider
 * is attached: the transport neither reads nor writes session storage. An
 * explicit auth-migration batch will inject the token provider here.
 */
export const apiClient = createApiClient({ baseUrl: apiBaseUrl })
