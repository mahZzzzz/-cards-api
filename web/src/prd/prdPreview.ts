import type { CreateCardRequest } from '../api/cards'
import type { PreviewPrdResponse, PrdDraftCard } from '../api/prd'
import { CARD_DESCRIPTION_MAX_LENGTH } from '../board/cardDetails.ts'

/**
 * The legacy `frontend/ui-logic.js` advisory wording. It is deliberately a
 * plain ASCII hyphen so the Vue preview matches the existing frontend exactly.
 */
export const PRD_DUPLICATE_MESSAGE =
  'Possible duplicate - review before adding'
export const PRD_FILE_REQUIRED_MESSAGE = 'Please select a PDF file.'
export const PRD_SELECTION_REQUIRED_MESSAGE = 'Please select at least one card.'
export const PRD_CREATE_AMBIGUOUS_MESSAGE =
  'The connection was lost after the request was sent. A selected card may already have been added. Check the board before trying again.'

export function prdAmbiguousCreateMessage(addedCount: number): string {
  if (addedCount <= 0) {
    return PRD_CREATE_AMBIGUOUS_MESSAGE
  }

  return `${addedCount} cards were added before the connection was lost. A selected card may already have been added. Check the board before trying again.`
}

export interface PrdDuplicateMatchView {
  readonly title: string
  readonly score: string | null
}

export interface PrdDuplicateNotice {
  readonly message: string
  readonly matches: readonly PrdDuplicateMatchView[]
}

export interface PrdDraft {
  /** Stable local identity for selection; drafts are replaced per preview. */
  readonly id: number
  readonly title: string
  readonly goal: string
  readonly prdSection: string
  readonly acceptanceCriteria: readonly string[]
  readonly dependencies: readonly string[]
  readonly duplicateNotice: PrdDuplicateNotice | null
}

export interface PrdPreviewModel {
  readonly drafts: readonly PrdDraft[]
  readonly ambiguities: readonly string[]
}

/**
 * Turn a draft's `duplicate_matches` into display rows, or null when there is
 * nothing to show (missing, non-array, empty, or entries without a usable
 * title). This is a direct port of `CardsUi.duplicateMatchesView`: the backend
 * flag is advisory only and never changes selection or creation behaviour.
 * Every returned string is plain text safe for Vue text interpolation.
 */
export function duplicateMatchesView(
  rawMatches: unknown,
): PrdDuplicateNotice | null {
  if (!Array.isArray(rawMatches)) {
    return null
  }

  const matches: PrdDuplicateMatchView[] = []

  for (const rawMatch of rawMatches) {
    if (!rawMatch || typeof rawMatch !== 'object') {
      continue
    }

    const match = rawMatch as { title?: unknown; similarity?: unknown }
    const title = typeof match.title === 'string' ? match.title.trim() : ''

    if (!title) {
      continue
    }

    const similarity = match.similarity
    const score =
      typeof similarity === 'number' && Number.isFinite(similarity)
        ? similarity.toFixed(2)
        : null

    matches.push({ title, score })
  }

  if (matches.length === 0) {
    return null
  }

  return { message: PRD_DUPLICATE_MESSAGE, matches }
}

function stringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === 'string')
    : []
}

function mapDraft(card: PrdDraftCard, id: number): PrdDraft {
  return {
    id,
    title: typeof card.title === 'string' ? card.title : '',
    goal: typeof card.goal === 'string' ? card.goal : '',
    prdSection:
      typeof card.prd_section === 'string' ? card.prd_section : '',
    acceptanceCriteria: stringList(card.acceptance_criteria),
    dependencies: stringList(card.dependencies),
    duplicateNotice: duplicateMatchesView(card.duplicate_matches),
  }
}

/**
 * Map the typed `/prd/preview` response into preview-only view models. The
 * generated fields are passed through unchanged; `possible_duplicate` is not
 * used to hide, deselect or block a draft, matching the legacy advisory UI.
 */
export function mapPrdPreview(breakdown: PreviewPrdResponse): PrdPreviewModel {
  const cards = Array.isArray(breakdown?.cards) ? breakdown.cards : []
  const ambiguities = Array.isArray(breakdown?.ambiguities)
    ? breakdown.ambiguities.filter(
        (item): item is string => typeof item === 'string',
      )
    : []

  return {
    drafts: cards.map((card, index) => mapDraft(card, index)),
    ambiguities,
  }
}

/**
 * Build the POST /cards payload exactly like the legacy Add Selected Cards
 * flow: trim the title, compose the description from goal, acceptance
 * criteria, dependencies and source, then cap it at the existing 1000
 * character contract. Persian text and ZWNJ pass through unchanged.
 */
export function planPrdDraftCreate(draft: PrdDraft): CreateCardRequest {
  const description = [
    `Goal: ${draft.goal}`,
    '',
    'Acceptance Criteria:',
    ...draft.acceptanceCriteria.map((criterion) => `- ${criterion}`),
    '',
    `Dependencies: ${draft.dependencies.join(', ') || 'None'}`,
    `Source: ${draft.prdSection}`,
  ]
    .join('\n')
    .slice(0, CARD_DESCRIPTION_MAX_LENGTH)

  return {
    title: draft.title.trim(),
    description,
  }
}

export function prdPreviewStatus(count: number): string {
  return `${count} draft cards generated successfully.`
}

export function prdCreateStatus(addedCount: number, failedCount: number): string {
  return `${addedCount} cards added to the board. ${failedCount} cards failed.`
}

export function prdAddConfirmationMessage(count: number): string {
  return `Add ${count} selected cards to the board?`
}
