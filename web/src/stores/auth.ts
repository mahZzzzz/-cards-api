import { defineStore, type Pinia } from 'pinia'
import { ApiError, type ApiClient } from '../api/client'
import {
  getCurrentUser,
  login as requestLogin,
  logout as requestLogout,
} from '../api/auth'
import {
  buildLoginCredentials,
  LOGIN_FAILED_MESSAGE,
  loginErrorMessage,
  mapLoginResponse,
  type LoginCredentials,
} from '../auth/login'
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
export {
  INVALID_CREDENTIALS_MESSAGE,
  LOGIN_FAILED_MESSAGE,
} from '../auth/login'

export type AuthLoginState = 'idle' | 'submitting'
export type AuthLogoutState = 'idle' | 'signing-out'

export const useAuthStore = defineStore('auth', {
  state: () => ({
    session: null as AuthSession | null,
    restored: false,
    expiredMessage: '',
    loginState: 'idle' as AuthLoginState,
    loginError: '',
    logoutState: 'idle' as AuthLogoutState,
    /**
     * Identifies the current login attempt. Logout and newer attempts bump it
     * so a late response from an earlier attempt can never install a session.
     */
    loginRequestId: 0,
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
    isSigningIn: (state): boolean => state.loginState === 'submitting',
    isSigningOut: (state): boolean => state.logoutState === 'signing-out',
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
    /**
     * Exchange credentials for the single session. Legacy behavior is
     * preserved: the username is trimmed, the password is sent verbatim, a
     * 401 reports invalid credentials, every other failure reports the generic
     * message, and the verified id is hydrated from GET /auth/me.
     */
    async signIn(
      input: LoginCredentials | unknown,
      client: ApiClient,
      storage: SessionStorageLike | null = defaultSessionStorage(),
    ): Promise<boolean> {
      if (this.loginState === 'submitting') {
        return false
      }

      const requestId = this.loginRequestId + 1
      this.loginRequestId = requestId
      this.loginState = 'submitting'
      this.loginError = ''
      this.expiredMessage = ''

      const credentials = buildLoginCredentials(input)
      if (!credentials) {
        this.loginState = 'idle'
        this.loginError = LOGIN_FAILED_MESSAGE
        return false
      }

      try {
        const response = await requestLogin(client, credentials)

        if (this.loginRequestId !== requestId) {
          return false
        }

        const session = mapLoginResponse(response)
        if (!session) {
          this.loginState = 'idle'
          this.loginError = LOGIN_FAILED_MESSAGE
          return false
        }

        this.setSession(session, storage)

        if (this.loginRequestId !== requestId) {
          return false
        }

        const hydrated = await this.hydrateIdentity(client, storage)

        if (this.loginRequestId !== requestId) {
          return false
        }

        if (!hydrated || this.session?.token !== session.token) {
          this.loginState = 'idle'
          return false
        }

        this.loginState = 'idle'
        this.loginError = ''
        return true
      } catch (error) {
        if (this.loginRequestId !== requestId) {
          return false
        }

        this.loginState = 'idle'
        this.loginError = loginErrorMessage(error)
        return false
      }
    },
    /**
     * Best-effort POST /auth/logout followed by an unconditional local clear.
     * A late 401 from this request cannot leave the expired banner behind, and
     * a newer session created while the request is in flight is preserved.
     */
    async signOut(
      client: ApiClient,
      storage: SessionStorageLike | null = defaultSessionStorage(),
    ): Promise<void> {
      const token = this.session?.token ?? null

      this.loginRequestId += 1
      this.loginState = 'idle'
      this.loginError = ''
      this.logoutState = 'signing-out'

      try {
        if (token) {
          await requestLogout(client)
        }
      } catch {
        // Local sign-out must succeed even when the server is unreachable.
      } finally {
        this.logoutState = 'idle'

        const current = this.session
        if (current === null || current.token === token) {
          this.clearSession(storage)
        }
      }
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
