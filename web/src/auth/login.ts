/**
 * Pure login helpers shared by the Vue auth store and tests.
 *
 * Messages mirror the existing vanilla frontend exactly, and API details are
 * never surfaced: a 401 always reads as invalid credentials while every other
 * failure uses the generic sign-in message.
 */

import { ApiError } from '../api/client.ts'
import { normalizeSession, type AuthSession } from './session.ts'

export const INVALID_CREDENTIALS_MESSAGE = 'Invalid username or password.'
export const LOGIN_FAILED_MESSAGE = 'Sign in failed. Please try again.'

export interface LoginCredentials {
  readonly username: string
  readonly password: string
}

/**
 * Match the legacy form: the username is trimmed, the password is sent
 * verbatim, and missing/non-string fields are refused before any request.
 */
export function buildLoginCredentials(
  input: unknown,
): LoginCredentials | null {
  if (!input || typeof input !== 'object') {
    return null
  }

  const candidate = input as Record<string, unknown>

  if (
    typeof candidate.username !== 'string' ||
    typeof candidate.password !== 'string'
  ) {
    return null
  }

  return {
    username: candidate.username.trim(),
    password: candidate.password,
  }
}

/**
 * Map the backend TokenResponse (`access_token`, `username`, `role`) to the
 * single legacy session shape. Invalid roles or tokens are rejected instead of
 * being stored.
 */
export function mapLoginResponse(raw: unknown): AuthSession | null {
  if (!raw || typeof raw !== 'object') {
    return null
  }

  const response = raw as Record<string, unknown>

  return normalizeSession({
    token: response.access_token,
    username: response.username,
    role: response.role,
  })
}

/** Only a 401 is reported as bad credentials; details are never echoed. */
export function loginErrorMessage(error: unknown): string {
  return error instanceof ApiError && error.status === 401
    ? INVALID_CREDENTIALS_MESSAGE
    : LOGIN_FAILED_MESSAGE
}
