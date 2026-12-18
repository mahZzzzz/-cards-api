import { defineStore, type Pinia } from 'pinia'
import { ApiError, type ApiClient } from '../api/client'
import { getCurrentUser } from '../api/auth'
import {
  applyMeIdentity,
  clearStoredSession,
  defaultSessionStorage,
  meHydrationNeeded,
  normalizeSession,
  normalizeRole,
  normalizeUserId,
  readStoredSession,
  SESSION_EXPIRED_MESSAGE,
  sessionsEqual,
  writeStoredSession,
  type AuthSession,
  type SessionStorageLike,
  type UserRole,
} from '../auth/session'

export {
  SESSION_EXPIRED_MESSAGE,
  SESSION_STORAGE_KEY,
} from '../auth/session'

export const useAuthStore = defineStore('auth', {
  state: () => ({
    session: null as AuthSession | null,
    restored: false,
    expiredMessage: '',
    /**
     * Increments whenever the session is replaced or cleared. Session-scoped
     * stores use it to invalidate in-flight responses from an earlier login.
     */
    sessionEpoch: 0,
  }),
  getters: {
    isAuthenticated: (state): boolean => state.session !== null,
    token: (state): string | null => state.session?.token ?? null,
    currentUserId: (state): number | null =>
      normalizeUserId(state.session?.id),
    currentRole: (state): UserRole | null =>
      normalizeRole(state.session?.role),
    currentUsername: (state): string => state.session?.username ?? '',
    identityLabel: (state): string =>
      state.session
        ? `${state.session.username} (${state.session.role})`
        : '',
    hasVerifiedIdentity: (state): boolean =>
      normalizeUserId(state.session?.id) !== null,
    sessionExpiredMessage: (state): string => state.expiredMessage,
  },
  actions: {
    restoreSession(
      storage: SessionStorageLike | null = defaultSessionStorage(),
    ): AuthSession | null {
      const next = readStoredSession(storage)
      const changed = !sessionsEqual(this.session, next)

      this.session = next
      this.restored = true
      this.expiredMessage = ''

      if (changed) {
        this.sessionEpoch += 1
      }

      return next
    },
    setSession(
      raw: unknown,
      storage: SessionStorageLike | null = defaultSessionStorage(),
    ): AuthSession | null {
      const next = normalizeSession(raw)
      if (!next) {
        return null
      }

      const changed = !sessionsEqual(this.session, next)
      this.session = next
      this.expiredMessage = ''
      writeStoredSession(next, storage)

      if (changed) {
        this.sessionEpoch += 1
      }

      return next
    },
    clearSession(
      storage: SessionStorageLike | null = defaultSessionStorage(),
    ): void {
      clearStoredSession(storage)

      const changed = this.session !== null
      this.session = null
      this.expiredMessage = ''

      if (changed) {
        this.sessionEpoch += 1
      }
    },
    dismissSessionExpiredMessage(): void {
      this.expiredMessage = ''
    },
    /**
     * Centralized 401 handler. A stale 401 from an earlier token must never
     * clear a newer session, so an explicit request token is matched against
     * the current session before anything is cleared.
     */
    handleUnauthorized(
      requestToken?: string | null,
      storage: SessionStorageLike | null = defaultSessionStorage(),
    ): void {
      if (requestToken !== undefined) {
        if (
          requestToken === null ||
          this.session?.token !== requestToken
        ) {
          return
        }
      }

      clearStoredSession(storage)

      const changed = this.session !== null
      this.session = null

      if (changed) {
        this.sessionEpoch += 1
      }

      this.expiredMessage = SESSION_EXPIRED_MESSAGE
    },
    /**
     * Resolve the verified numeric identity from GET /auth/me for legacy
     * sessions that only stored username/role/token. A non-401 failure leaves
     * the working session intact; 401 expires it through the central handler.
     */
    async hydrateIdentity(
      client: ApiClient,
      storage: SessionStorageLike | null = defaultSessionStorage(),
    ): Promise<AuthSession | null> {
      const session = this.session
      if (!session || !meHydrationNeeded(session)) {
        return session
      }

      const epoch = this.sessionEpoch
      const token = session.token

      try {
        const me = await getCurrentUser(client)

        if (
          this.sessionEpoch !== epoch ||
          this.session?.token !== token
        ) {
          return this.session
        }

        const updated = applyMeIdentity(session, me)
        if (!updated) {
          return this.session
        }

        return this.setSession(updated, storage)
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) {
          this.handleUnauthorized(token, storage)
          return null
        }

        return this.session
      }
    },
  },
})

export interface SessionResettableStore {
  resetSessionState(): void
}

const boundStores = new WeakSet<object>()

/**
 * Reset session-scoped data synchronously whenever the auth session epoch
 * changes (logout, expiry or a different user/token). Subscriptions are
 * detached so they follow the Pinia store lifetime.
 */
export function bindAuthSessionReset(
  store: SessionResettableStore,
  pinia?: Pinia,
): void {
  const key = store as object
  if (boundStores.has(key)) {
    return
  }

  boundStores.add(key)

  const authStore = useAuthStore(pinia)
  let epoch = authStore.sessionEpoch

  authStore.$subscribe(
    (_mutation, state) => {
      if (state.sessionEpoch !== epoch) {
        epoch = state.sessionEpoch
        store.resetSessionState()
      }
    },
    { flush: 'sync', detached: true },
  )
}
