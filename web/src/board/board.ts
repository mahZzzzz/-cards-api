import type { ApiSchemas } from '../api/client'

export type Card = ApiSchemas['CardRead']
export type CardStatus = ApiSchemas['CardStatus']
export type Comment = ApiSchemas['CommentRead']

export interface BoardColumnDefinition {
  readonly status: CardStatus
  readonly label: string
}

/**
 * Column order and labels mirror the existing vanilla board in
 * `frontend/index.html` so both frontends read the same way during migration.
 */
export const BOARD_COLUMNS: readonly BoardColumnDefinition[] = [
  { status: 'spec', label: 'Specification' },
  { status: 'ready', label: 'Ready' },
  { status: 'in_progress', label: 'In Progress' },
  { status: 'review', label: 'Review' },
  { status: 'done', label: 'Done' },
]

export interface BoardGroup {
  readonly column: BoardColumnDefinition
  readonly cards: readonly Card[]
}

export const MY_CARDS_UNAVAILABLE_MESSAGE =
  'My Cards is unavailable because your account ID could not be verified. Please sign in again.'

export type CardsRequestPlan =
  | { readonly mode: 'all' }
  | { readonly mode: 'mine'; readonly assigneeId: number }

/**
 * Identity is injected by the caller until the auth-migration batch. Only a
 * positive integer (the shape of a verified `/auth/me` user id) is accepted.
 */
export function normalizeUserId(value: unknown): number | null {
  if (typeof value !== 'number') {
    return null
  }

  return Number.isInteger(value) && value > 0 ? value : null
}

/** Resolve the GET /cards query for the My Cards toggle. */
export function planCardsRequest(
  myCardsEnabled: boolean,
  userId: unknown,
): CardsRequestPlan | null {
  if (!myCardsEnabled) {
    return { mode: 'all' }
  }

  const assigneeId = normalizeUserId(userId)
  if (assigneeId === null) {
    return null
  }

  return { mode: 'mine', assigneeId }
}

export function myCardsStatusMessage(
  assigneeId: number,
  count: number,
): string {
  const effective = Number.isFinite(count) && count > 0 ? Math.trunc(count) : 0

  if (effective === 0) {
    return `My Cards: no cards are assigned to account #${assigneeId}.`
  }

  return `My Cards: showing ${effective} assigned card(s) for account #${assigneeId}.`
}

/**
 * Distribute cards into the five board columns. Server order is preserved both
 * across the returned columns (the fixed board order) and within each column
 * (the order returned by the API). Cards carrying a status outside the five
 * known columns are ignored, matching the vanilla renderer.
 */
export function groupCardsByStatus(cards: readonly Card[]): BoardGroup[] {
  const buckets = new Map<CardStatus, Card[]>()
  for (const column of BOARD_COLUMNS) {
    buckets.set(column.status, [])
  }

  for (const card of cards) {
    const bucket = buckets.get(card.status)
    if (bucket) {
      bucket.push(card)
    }
  }

  return BOARD_COLUMNS.map((column) => ({
    column,
    cards: buckets.get(column.status) ?? [],
  }))
}

const CONTROL_CHARS = /[\u0000-\u001F\u007F]/g
const MAX_DETAIL_LENGTH = 300

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0
}

function safeStringify(value: unknown): string {
  try {
    return typeof value === 'string' ? value : JSON.stringify(value)
  } catch {
    return ''
  }
}

/**
 * Bounded, control-character-free text from a server-provided error detail
 * (plain string or pydantic-style array of `{ msg }` items). Missing, generic
 * ("HTTP 403") or empty details fall back to the caller's static message.
 * Never returns raw transport errors; the result is rendered only through Vue
 * text interpolation, never as HTML.
 */
export function sanitizeBoardError(detail: unknown, fallback: string): string {
  let message = ''

  if (typeof detail === 'string') {
    message = detail
  } else if (Array.isArray(detail)) {
    message = detail
      .map((item) => {
        if (
          item &&
          typeof item === 'object' &&
          isNonEmptyString((item as { msg?: unknown }).msg)
        ) {
          return (item as { msg: string }).msg
        }

        return safeStringify(item)
      })
      .filter(isNonEmptyString)
      .join('; ')
  } else if (typeof detail === 'number' || typeof detail === 'boolean') {
    message = String(detail)
  }

  message = String(message).replace(CONTROL_CHARS, '').trim()

  if (!message || /^HTTP\b/i.test(message)) {
    return fallback
  }

  return message.slice(0, MAX_DETAIL_LENGTH)
}
