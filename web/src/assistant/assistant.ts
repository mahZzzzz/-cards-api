import { ApiError, type ApiClient } from '../api/client.ts'
import type { AssistantChatResponse } from '../api/assistant'
import {
  createCard,
  createComment,
  updateCard,
  type CreateCardRequest,
  type CreateCommentRequest,
  type UpdateCardRequest,
} from '../api/cards.ts'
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
export const ASSISTANT_CONFIRMING_MESSAGE =
  'Saving the confirmed change...'
export const ASSISTANT_CONFIRMED_MESSAGE =
  'The board was updated successfully.'
export const ASSISTANT_CONFIRMED_STATUS_MESSAGE = 'Change saved.'
export const ASSISTANT_CANCELLED_MESSAGE =
  'Proposal cancelled. No changes were made.'
export const ASSISTANT_CONFIRM_ERROR_MESSAGE =
  'Could not apply the change.'
export const ASSISTANT_CONFIRM_AMBIGUOUS_MESSAGE =
  'The connection was lost after the request was sent. The change may already have been applied. Check the board and comments before trying again.'
export const ASSISTANT_CANCELLED_AMBIGUOUS_MESSAGE =
  'Proposal discarded. The change may already have been applied; check the board and comments before continuing.'
export const ASSISTANT_UNSUPPORTED_PROPOSAL_MESSAGE =
  'This proposal cannot be applied.'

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

export type ProposalConfirmationPlan =
  | {
      readonly ok: true
      readonly action: 'create_card'
      readonly payload: CreateCardRequest
    }
  | {
      readonly ok: true
      readonly action: 'move_card'
      readonly cardId: number
      readonly payload: UpdateCardRequest
    }
  | {
      readonly ok: true
      readonly action: 'add_comment'
      readonly cardId: number
      readonly payload: CreateCommentRequest
    }
  | { readonly ok: false; readonly message: string }

export type ConfirmableProposalPlan = Extract<
  ProposalConfirmationPlan,
  { ok: true }
>

function isPositiveCardId(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value > 0
}

/**
 * Map the legacy assistant proposal contract onto the existing typed card
 * endpoints without changing its payload rules. No request is made here; the
 * plan is only executed after an explicit user confirmation. Proposal text is
 * copied verbatim so Persian text and ZWNJ are preserved.
 */
export function planProposalConfirmation(
  proposal: AssistantProposal | null | undefined,
): ProposalConfirmationPlan {
  if (!proposal) {
    return { ok: false, message: ASSISTANT_UNSUPPORTED_PROPOSAL_MESSAGE }
  }

  if (proposal.action === 'create_card') {
    if (typeof proposal.title !== 'string') {
      return { ok: false, message: ASSISTANT_UNSUPPORTED_PROPOSAL_MESSAGE }
    }

    const payload: CreateCardRequest = {
      title: proposal.title,
      description:
        typeof proposal.description === 'string' ? proposal.description : '',
    }

    // Matches the legacy client: only a truthy assignee is included.
    if (typeof proposal.assignee === 'string' && proposal.assignee) {
      payload.assignee = proposal.assignee
    }

    return { ok: true, action: 'create_card', payload }
  }

  if (proposal.action === 'move_card') {
    if (
      !isPositiveCardId(proposal.card_id) ||
      typeof proposal.status !== 'string'
    ) {
      return { ok: false, message: ASSISTANT_UNSUPPORTED_PROPOSAL_MESSAGE }
    }

    return {
      ok: true,
      action: 'move_card',
      cardId: proposal.card_id,
      payload: {
        status: proposal.status as UpdateCardRequest['status'],
      },
    }
  }

  if (proposal.action === 'add_comment') {
    if (
      !isPositiveCardId(proposal.card_id) ||
      typeof proposal.text !== 'string'
    ) {
      return { ok: false, message: ASSISTANT_UNSUPPORTED_PROPOSAL_MESSAGE }
    }

    return {
      ok: true,
      action: 'add_comment',
      cardId: proposal.card_id,
      payload: { text: proposal.text },
    }
  }

  return { ok: false, message: ASSISTANT_UNSUPPORTED_PROPOSAL_MESSAGE }
}

/** Execute a validated proposal plan through the existing backend endpoints. */
export async function executeProposalConfirmation(
  plan: ConfirmableProposalPlan,
  client: ApiClient,
): Promise<void> {
  if (plan.action === 'create_card') {
    await createCard(client, plan.payload)
    return
  }

  if (plan.action === 'move_card') {
    await updateCard(client, plan.cardId, plan.payload)
    return
  }

  await createComment(client, plan.cardId, plan.payload)
}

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
