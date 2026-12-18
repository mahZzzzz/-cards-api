/**
 * Pure session helpers shared by the Vue auth store and tests.
 *
 * The shape and storage key mirror the existing vanilla frontend exactly:
 * sessions live in the per-tab `sessionStorage` entry `cardsBoardSession` as
 * `{ token, username, role, id? }`. The token is opaque to this module.
 */

export const SESSION_STORAGE_KEY = 'cardsBoardSession'
export const SESSION_EXPIRED_MESSAGE =
  'Your session expired. Please sign in again.'

export const VALID_ROLES = ['admin', 'member', 'agent'] as const
export type UserRole = (typeof VALID_ROLES)[number]

export interface AuthSession {
  readonly token: string
  readonly username: string
  readonly role: UserRole
  readonly id?: number
}

export interface SessionStorageLike {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem(key: string): void
}

export function normalizeRole(value: unknown): UserRole | null {
  return typeof value === 'string' &&
    (VALID_ROLES as readonly string[]).includes(value)
    ? (value as UserRole)
    : null
}

export function normalizeUserId(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value > 0
    ? value
    : null
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0
}

/**
 * Validate and clean a stored or freshly issued session. A legacy session
 * without a numeric id stays valid (its id is hydrated from `/auth/me`); a
 * malformed id is dropped rather than invalidating the whole session.
 */
export function normalizeSession(raw: unknown): AuthSession | null {
  if (!raw || typeof raw !== 'object') {
    return null
  }

  const candidate = raw as Record<string, unknown>

  if (
    !isNonEmptyString(candidate.token) ||
    typeof candidate.username !== 'string' ||
    normalizeRole(candidate.role) === null
  ) {
    return null
  }

  const clean: AuthSession = {
    token: candidate.token,
    username: candidate.username,
    role: candidate.role as UserRole,
  }

  const id = normalizeUserId(candidate.id)
  if (id !== null) {
    return { ...clean, id }
  }

  return clean
}

/** `/auth/me` is only needed when a valid session lacks a verified id. */
export function meHydrationNeeded(session: unknown): boolean {
  const clean = normalizeSession(session)
  return clean !== null && !Object.prototype.hasOwnProperty.call(clean, 'id')
}

/**
 * Merge the authoritative `/auth/me` identity into a session. Server values
 * replace cached username/role/id; the opaque token is never replaced.
 */
export function applyMeIdentity(
  session: unknown,
  me: unknown,
): AuthSession | null {
  const clean = normalizeSession(session)
  if (!clean || !me || typeof me !== 'object') {
    return null
  }

  const identity = me as Record<string, unknown>
  const id = normalizeUserId(identity.id)
  const role = normalizeRole(identity.role)

  if (
    id === null ||
    typeof identity.username !== 'string' ||
    role === null
  ) {
    return null
  }

  return {
    token: clean.token,
    username: identity.username,
    role,
    id,
  }
}

export function sessionsEqual(
  left: AuthSession | null,
  right: AuthSession | null,
): boolean {
  if (left === right) {
    return true
  }

  if (!left || !right) {
    return false
  }

  return (
    left.token === right.token &&
    left.username === right.username &&
    left.role === right.role &&
    left.id === right.id
  )
}

export function defaultSessionStorage(): SessionStorageLike | null {
  try {
    const candidate = (
      globalThis as { sessionStorage?: SessionStorageLike }
    ).sessionStorage

    return candidate ?? null
  } catch {
    return null
  }
}

export function readStoredSession(
  storage: SessionStorageLike | null = defaultSessionStorage(),
): AuthSession | null {
  if (!storage) {
    return null
  }

  try {
    const raw = storage.getItem(SESSION_STORAGE_KEY)
    if (!raw) {
      return null
    }

    return normalizeSession(JSON.parse(raw))
  } catch {
    return null
  }
}

export function writeStoredSession(
  session: AuthSession | null,
  storage: SessionStorageLike | null = defaultSessionStorage(),
): boolean {
  if (!storage) {
    return false
  }

  const clean = normalizeSession(session)
  if (!clean) {
    return false
  }

  try {
    storage.setItem(SESSION_STORAGE_KEY, JSON.stringify(clean))
    return true
  } catch {
    return false
  }
}

export function clearStoredSession(
  storage: SessionStorageLike | null = defaultSessionStorage(),
): void {
  if (!storage) {
    return
  }

  try {
    storage.removeItem(SESSION_STORAGE_KEY)
  } catch {
    // Storage can be unavailable/blocked; clearing in-memory state still works.
  }
}
