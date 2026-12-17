import type { CreateCardRequest } from '../api/cards'
import {
  CARD_DESCRIPTION_MAX_LENGTH,
  CARD_TITLE_MAX_LENGTH,
} from './cardDetails.ts'

export const CARD_CREATE_VALIDATION_MESSAGE =
  'Please check the title and description lengths.'

export type CardCreateField = 'title' | 'description'

export interface CardCreateFields {
  readonly title?: unknown
  readonly description?: unknown
}

export type CardCreatePlan =
  | { readonly ok: true; readonly payload: CreateCardRequest }
  | {
      readonly ok: false
      readonly message: string
      readonly field: CardCreateField
    }

/**
 * Validate and trim the Create Card fields the same way the legacy form and
 * backend CardCreate contract do. Only title and description are accepted
 * here; status is assigned by the server and assignment remains in Card
 * Details. Persian text and ZWNJ inside the text are preserved.
 */
export function planCardCreate(fields: CardCreateFields): CardCreatePlan {
  const title = typeof fields.title === 'string' ? fields.title.trim() : ''
  const description =
    typeof fields.description === 'string' ? fields.description.trim() : ''

  if (!title || title.length > CARD_TITLE_MAX_LENGTH) {
    return {
      ok: false,
      field: 'title',
      message: CARD_CREATE_VALIDATION_MESSAGE,
    }
  }

  if (description.length > CARD_DESCRIPTION_MAX_LENGTH) {
    return {
      ok: false,
      field: 'description',
      message: CARD_CREATE_VALIDATION_MESSAGE,
    }
  }

  return { ok: true, payload: { title, description } }
}
