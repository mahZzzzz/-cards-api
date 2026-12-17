import type { UpdateCardRequest } from '../api/cards'
import type { Card, CardStatus } from './board'

export const VALID_ROLES = ['admin', 'member', 'agent'] as const
export type UserRole = (typeof VALID_ROLES)[number]

/**
 * Mirror of the backend users.role CHECK ('admin', 'member', 'agent').
 * Anything else is treated as an unavailable identity.
 */
export function normalizeRole(value: unknown): UserRole | null {
  return typeof value === 'string' &&
    (VALID_ROLES as readonly string[]).includes(value)
    ? (value as UserRole)
    : null
}

const NEXT_STAGE: Partial<Record<CardStatus, CardStatus>> = {
  spec: 'ready',
  ready: 'in_progress',
  in_progress: 'review',
  review: 'done',
}

export interface NextStageDecision {
  readonly visible: boolean
  readonly nextStatus: CardStatus | null
  readonly terminal: boolean
  readonly blocked: boolean
  readonly message: string | null
}

/**
 * Role-aware Next Stage visibility matching `frontend/ui-logic.js` and the
 * backend's ALLOWED_TRANSITIONS plus Batch D agent denials. This is
 * information/defense in depth only: the server remains authoritative and
 * still answers a forbidden PATCH with a sanitized 403 detail.
 */
export function nextStageAction(
  role: unknown,
  status: CardStatus | string | null | undefined,
): NextStageDecision {
  if (status === 'done') {
    return {
      visible: true,
      nextStatus: null,
      terminal: true,
      blocked: false,
      message: null,
    }
  }

  if (normalizeRole(role) === null) {
    return {
      visible: false,
      nextStatus: null,
      terminal: false,
      blocked: true,
      message: null,
    }
  }

  const next = typeof status === 'string' ? NEXT_STAGE[status as CardStatus] : undefined

  if (!next) {
    return {
      visible: true,
      nextStatus: null,
      terminal: true,
      blocked: false,
      message: null,
    }
  }

  if (role === 'agent' && (status === 'spec' || status === 'review')) {
    return {
      visible: false,
      nextStatus: next,
      terminal: false,
      blocked: true,
      message:
        status === 'spec'
          ? 'Agents cannot approve specs. A human must move this card to Ready.'
          : 'Agents cannot move cards to Done. A human must validate and close this card.',
    }
  }

  return {
    visible: true,
    nextStatus: next,
    terminal: false,
    blocked: false,
    message: null,
  }
}

export const CARD_TITLE_MAX_LENGTH = 100
export const CARD_DESCRIPTION_MAX_LENGTH = 1000
export const CARD_EDIT_VALIDATION_MESSAGE =
  'Please check the title and description lengths.'

export interface CardEditFields {
  readonly title?: unknown
  readonly description?: unknown
}

export interface CardEditPayload {
  readonly title: string
  readonly description: string
}

export type CardEditPlan =
  | { readonly ok: true; readonly payload: CardEditPayload }
  | { readonly ok: false; readonly message: string }

/**
 * Validate and trim the editable title/description fields the same way the
 * vanilla Edit Card form does. Persian text and ZWNJ pass through unchanged
 * apart from surrounding whitespace, and the server still validates the
 * stored payload.
 */
export function planCardEdit(fields: CardEditFields): CardEditPlan {
  const title = typeof fields.title === 'string' ? fields.title.trim() : ''
  const description =
    typeof fields.description === 'string' ? fields.description.trim() : ''

  if (
    !title ||
    title.length > CARD_TITLE_MAX_LENGTH ||
    description.length > CARD_DESCRIPTION_MAX_LENGTH
  ) {
    return { ok: false, message: CARD_EDIT_VALIDATION_MESSAGE }
  }

  return { ok: true, payload: { title, description } }
}

/**
 * Positive whole account id accepted from API JSON values. Mirrors the
 * vanilla frontend's display-only parsing without inventing user data.
 */
export function parseAccountId(value: unknown): number | null {
  if (typeof value === 'number') {
    return Number.isInteger(value) && value > 0 ? value : null
  }

  if (typeof value !== 'string') {
    return null
  }

  const text = value.trim()
  if (!/^\d+$/.test(text)) {
    return null
  }

  const parsed = parseInt(text, 10)
  return parsed > 0 ? parsed : null
}

export interface AssignmentSaveInput {
  readonly text?: unknown
  readonly accountIdRaw?: unknown
  readonly originalText?: unknown
  readonly originalAccountId?: unknown
}

export type AssignmentSavePlan =
  | {
      readonly mode: 'conflict' | 'invalid-id' | 'noop'
      readonly payload: null
      readonly message: string
    }
  | {
      readonly mode: 'identity'
      readonly payload: UpdateCardRequest
      readonly message?: undefined
    }
  | {
      readonly mode: 'legacy'
      readonly payload: UpdateCardRequest
      readonly message?: undefined
    }

/**
 * Decide the single PATCH body for the assignment form, using the values
 * pre-filled when the modal opened as the baseline. This mirrors the legacy
 * `CardsUi.assignmentSavePlan` rules: both edited is a local conflict, a dirty
 * invalid account ID is rejected locally, exactly one representation is sent,
 * and clearing a legacy name directs the user to Remove Assignment.
 */
export function assignmentSavePlan(
  input: AssignmentSaveInput,
): AssignmentSavePlan {
  const rawText = typeof input.text === 'string' ? input.text.trim() : ''
  const originalText =
    typeof input.originalText === 'string' ? input.originalText.trim() : ''
  const rawId = input.accountIdRaw
  const idEntered =
    rawId !== null &&
    rawId !== undefined &&
    String(rawId).trim() !== ''
  const parsedId = parseAccountId(rawId)
  const parsedOriginal = parseAccountId(input.originalAccountId)

  const textChanged = rawText !== originalText
  let idChanged = (idEntered ? parsedId : null) !== parsedOriginal

  if (idEntered && !parsedId) {
    // Junk in the id field counts as editing it, even when it would
    // otherwise compare equal to the stored value.
    idChanged = true
  }

  if (textChanged && idChanged) {
    return {
      mode: 'conflict',
      payload: null,
      message:
        "Cannot set both 'assignee' and 'assignee_id' - use one " +
        'assignment form at a time.',
    }
  }

  if (idChanged) {
    if (!parsedId) {
      return {
        mode: 'invalid-id',
        payload: null,
        message: 'Account ID must be a positive whole number.',
      }
    }

    return { mode: 'identity', payload: { assignee_id: parsedId } }
  }

  if (textChanged) {
    if (!rawText) {
      return {
        mode: 'noop',
        payload: null,
        message: 'To clear the assignment, use Remove Assignment.',
      }
    }

    return { mode: 'legacy', payload: { assignee: rawText } }
  }

  return {
    mode: 'noop',
    payload: null,
    message: 'Nothing to change - edit a name or an account ID.',
  }
}

export type AssignToMePlan =
  | {
      readonly mode: 'unavailable'
      readonly payload: null
      readonly message: string
    }
  | {
      readonly mode: 'identity'
      readonly payload: UpdateCardRequest
      readonly assigneeId: number
      readonly message?: undefined
    }

function normalizeIdentityId(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value > 0
    ? value
    : null
}

/**
 * "Assign to me" may only use the verified positive integer identity id.
 * Missing or unverified identities are refused locally instead of guessed.
 */
export function assignToMePlan(verifiedId: unknown): AssignToMePlan {
  const id = normalizeIdentityId(verifiedId)

  if (id === null) {
    return {
      mode: 'unavailable',
      payload: null,
      message:
        'Your verified account identity is unavailable. Please sign in again.',
    }
  }

  return { mode: 'identity', payload: { assignee_id: id }, assigneeId: id }
}

export type AssignmentClearPlan =
  | {
      readonly mode: 'identity' | 'legacy'
      readonly payload: UpdateCardRequest
      readonly message?: undefined
    }
  | {
      readonly mode: 'noop'
      readonly payload: null
      readonly message: string
    }

/**
 * Remove Assignment clears only the active representation. Identity wins on
 * inconsistent rows, matching the legacy planner and server rules.
 */
export function assignmentClearPlan(
  card: Card | null | undefined,
): AssignmentClearPlan {
  if (card && parseAccountId(card.assignee_id) !== null) {
    return { mode: 'identity', payload: { assignee_id: null } }
  }

  if (card && typeof card.assignee === 'string' && card.assignee.length > 0) {
    return { mode: 'legacy', payload: { assignee: null } }
  }

  return {
    mode: 'noop',
    payload: null,
    message: 'This card is already unassigned.',
  }
}

export const COMMENT_MAX_LENGTH = 5000
export const COMMENT_VALIDATION_MESSAGE = 'Please enter a comment.'
export const COMMENT_TOO_LONG_MESSAGE =
  'Comments must be 5000 characters or fewer.'

export type CommentCreatePlan =
  | { readonly ok: true; readonly payload: { readonly text: string } }
  | { readonly ok: false; readonly message: string }

export function planCommentCreate(text: unknown): CommentCreatePlan {
  const value = typeof text === 'string' ? text.trim() : ''

  if (!value) {
    return { ok: false, message: COMMENT_VALIDATION_MESSAGE }
  }

  if (value.length > COMMENT_MAX_LENGTH) {
    return { ok: false, message: COMMENT_TOO_LONG_MESSAGE }
  }

  return { ok: true, payload: { text: value } }
}

export function canDeleteCards(role: unknown): boolean {
  return normalizeRole(role) === 'admin'
}

export const CARD_DELETE_CONFIRMATION_MESSAGE =
  'Are you sure you want to delete this card?'

export function confirmCardDelete(
  confirmFn: ((message: string) => boolean) | null | undefined,
): boolean {
  if (typeof confirmFn !== 'function') {
    return false
  }

  return confirmFn(CARD_DELETE_CONFIRMATION_MESSAGE) === true
}

/**
 * Read-only assignment label matching the vanilla details modal: identity rows
 * show only "Account #N" (never an invented name), legacy free text is shown
 * exactly, and a viewer marker is added only when the verified id matches.
 */
export function assignmentDisplay(card: Card | null, viewerId?: unknown): string {
  if (!card) {
    return 'Unassigned'
  }

  const id = parseAccountId(card.assignee_id)

  if (id !== null) {
    const parts = [`Account #${id}`]

    if (typeof card.assignee === 'string' && card.assignee.length > 0) {
      parts.push(`(legacy text: "${card.assignee}")`)
    }

    if (parseAccountId(viewerId) === id) {
      parts.push('(you)')
    }

    return parts.join(' ')
  }

  if (typeof card.assignee === 'string' && card.assignee.length > 0) {
    return card.assignee
  }

  return 'Unassigned'
}

/** Display status the same way the vanilla details modal does. */
export function formatCardStatus(status: CardStatus): string {
  return status.replaceAll('_', ' ')
}

/** Match the vanilla modal's empty-description fallback. */
export function formatCardDescription(description: string): string {
  return description || 'No description'
}

export function isEscapeKey(key: string): boolean {
  return key === 'Escape'
}

export function isBackdropClick(
  target: EventTarget | null,
  currentTarget: EventTarget | null,
): boolean {
  return target !== null && target === currentTarget
}

export const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(',')

/** Collect currently tabbable controls inside the dialog. */
export function getFocusableElements(root: ParentNode): HTMLElement[] {
  return Array.from(
    root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter(
    (element) =>
      !element.hasAttribute('hidden') &&
      element.getAttribute('aria-hidden') !== 'true',
  )
}

/**
 * Compute the next tabbable index, wrapping at both ends. A negative current
 * index (focus outside the dialog) starts at the first control, or the last
 * when Shift+Tab is held.
 */
export function nextFocusIndex(
  count: number,
  currentIndex: number,
  backwards: boolean,
): number {
  if (!Number.isFinite(count) || count <= 0) {
    return -1
  }

  const total = Math.trunc(count)
  if (
    !Number.isInteger(currentIndex) ||
    currentIndex < 0 ||
    currentIndex >= total
  ) {
    return backwards ? total - 1 : 0
  }

  return (currentIndex + (backwards ? -1 : 1) + total) % total
}
