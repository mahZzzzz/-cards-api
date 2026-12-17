import { ApiError } from '../api/client.ts'
import type { AssistantChatResponse } from '../api/assistant'
import { sanitizeBoardError } from '../board/board.ts'

export const ASSISTANT_LOADING_MESSAGE = 'Assistant is thinking...'
export const ASSISTANT_ERROR_MESSAGE =
  "Sorry, I couldn't process your message. Please try again."
export const ASSISTANT_PENDING_MESSAGE =
  'Review the proposed change. No changes have been made.'
export const ASSISTANT_PREVIEW_NOTE =
  'Read-only preview. No changes have been made.'
export const ASSISTANT_EMPTY_MESSAGE = 'No messages yet.'
export const ASSISTANT_PROPOSAL_FALLBACK = 'Apply this proposed change.'

/**
 * The backend returns the proposal as an open object (`dict | None`). Keep the
 * object's own fields unchanged so the supported create_card, move_card and
 * add_comment structures stay intact; only rendering reads known fields.
 */
export type AssistantProposal = Readonly<Record<string, unknown>>

export interface AssistantReplyModel {
  readonly reply: string
  readonly proposal: AssistantProposal | null
}

/** Trim the prompt locally without touching Persian text or ZWNJ. */
export function normalizeAssistantPrompt(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

export function mapAssistantProposal(value: unknown): AssistantProposal | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    return null
  }

  return { ...(value as Record<string, unknown>) }
}

export function mapAssistantReply(
  response: AssistantChatResponse | null | undefined,
): AssistantReplyModel {
  const record = (response ?? {}) as {
    reply?: unknown
    proposal?: unknown
  }

  return {
    reply: typeof record.reply === 'string' ? record.reply : '',
    proposal: mapAssistantProposal(record.proposal),
  }
}

/**
 * Read-only proposal wording, preserved verbatim from the legacy frontend's
 * `describeProposal`. Only the three supported actions have specific text;
 * anything else keeps the legacy fallback.
 */
export function describeProposal(
  proposal: AssistantProposal | null | undefined,
): string {
  if (!proposal) {
    return ASSISTANT_PROPOSAL_FALLBACK
  }

  if (proposal.action === 'create_card') {
    return `Create a card titled "${String(proposal.title)}".`
  }

  if (proposal.action === 'move_card') {
    const status = String(proposal.status).replaceAll('_', ' ')
    return `Move card #${String(proposal.card_id)} to "${status}".`
  }

  if (proposal.action === 'add_comment') {
    return (
      `Add a comment by ${String(proposal.author)} ` +
      `to card #${String(proposal.card_id)}.`
    )
  }

  return ASSISTANT_PROPOSAL_FALLBACK
}

export const describeAssistantProposal = describeProposal

/**
 * Client-error details stay plain text; server failures and transport errors
 * use the static legacy apology so stack traces or secrets are never shown.
 */
export function sanitizeAssistantError(
  error: unknown,
  fallback = ASSISTANT_ERROR_MESSAGE,
): string {
  if (!(error instanceof ApiError) || error.status >= 500) {
    return fallback
  }

  return sanitizeBoardError(error.detail, fallback)
}
