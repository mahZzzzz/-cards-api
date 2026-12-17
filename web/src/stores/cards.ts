import { defineStore } from 'pinia'
import { ApiError, type ApiClient } from '../api/client'
import {
  getCard,
  listCards,
  listComments,
  updateCard as patchCard,
  type UpdateCardRequest,
} from '../api/cards'
import { apiClient } from '../api/instance'
import {
  groupCardsByStatus,
  MY_CARDS_UNAVAILABLE_MESSAGE,
  myCardsStatusMessage,
  normalizeUserId,
  planCardsRequest,
  sanitizeBoardError,
  type Card,
  type Comment,
} from '../board/board'
import {
  nextStageAction,
  normalizeRole,
  planCardEdit,
  type CardEditFields,
  type UserRole,
} from '../board/cardDetails'

export type BoardLoadState = 'idle' | 'loading' | 'ready' | 'error'
export type CardDetailsLoadState = BoardLoadState
export type CardMutationState = 'idle' | 'saving'

export const BOARD_LOAD_ERROR_MESSAGE = 'Could not load the cards board.'
export const CARD_DETAILS_LOAD_ERROR_MESSAGE = 'Could not load card details.'
export const COMMENTS_LOAD_ERROR_MESSAGE = 'Could not load comments.'
export const CARD_SAVE_ERROR_MESSAGE = 'Could not save changes.'
export const NEXT_STAGE_ERROR_MESSAGE =
  'Could not move the card to the next stage.'
export const TERMINAL_STAGE_MESSAGE =
  'This card cannot move to another stage.'
export const BLOCKED_STAGE_MESSAGE =
  'You cannot move this card to the next stage.'

function sanitizeRequestError(error: unknown, fallback: string): string {
  return error instanceof ApiError
    ? sanitizeBoardError(error.detail, fallback)
    : fallback
}

/**
 * Mutation errors expose only sanitized API validation/permission details for
 * client errors; server failures and transport exceptions stay behind the
 * static fallback so raw stack traces or secrets are never rendered.
 */
function sanitizeMutationError(error: unknown, fallback: string): string {
  if (!(error instanceof ApiError) || error.status >= 500) {
    return fallback
  }

  return sanitizeBoardError(error.detail, fallback)
}

export const useCardsStore = defineStore('cards', {
  state: () => ({
    cards: [] as Card[],
    loadState: 'idle' as BoardLoadState,
    errorMessage: '',
    myCardsEnabled: false,
    currentUserId: null as number | null,
    currentRole: null as UserRole | null,
    selectedCard: null as Card | null,
    detailsOpen: false,
    editOpen: false,
    cardDetailsLoadState: 'idle' as CardDetailsLoadState,
    cardDetailsError: '',
    cardMutationState: 'idle' as CardMutationState,
    cardMutationError: '',
    mutationRequestId: 0,
    comments: [] as Comment[],
    commentsLoadState: 'idle' as CardDetailsLoadState,
    commentsError: '',
    detailsRequestId: 0,
  }),
  getters: {
    groups: (state) => groupCardsByStatus(state.cards),
    hasCards: (state) => state.cards.length > 0,
    canUseMyCards: (state) => normalizeUserId(state.currentUserId) !== null,
    filterNotice: (state): string => {
      if (normalizeUserId(state.currentUserId) === null) {
        return MY_CARDS_UNAVAILABLE_MESSAGE
      }

      if (!state.myCardsEnabled || state.loadState !== 'ready') {
        return ''
      }

      return myCardsStatusMessage(state.currentUserId as number, state.cards.length)
    },
  },
  actions: {
    /**
     * Identity is an injectable view dependency supplied by the host until the
     * auth-migration batch. Invalid or missing ids clear the filter instead of
     * pretending the full board is a filtered view.
     */
    setCurrentUserId(userId: unknown): void {
      this.currentUserId = normalizeUserId(userId)

      if (this.currentUserId === null) {
        this.myCardsEnabled = false
      }
    },
    /**
     * Role is supplied by the host until the auth-migration batch. Only the
     * three backend roles are accepted; anything else cannot see Next Stage.
     */
    setCurrentRole(role: unknown): void {
      this.currentRole = normalizeRole(role)
    },
    async setMyCardsEnabled(
      enabled: boolean,
      client: ApiClient = apiClient,
    ): Promise<void> {
      if (enabled && !this.canUseMyCards) {
        this.myCardsEnabled = false
        return
      }

      this.myCardsEnabled = enabled
      await this.loadBoard(client)
    },
    /**
     * Read-only board load. The optional client parameter is a seam for tests
     * and future composition; production calls use the shared transport.
     */
    async loadBoard(client: ApiClient = apiClient): Promise<void> {
      const plan = planCardsRequest(this.myCardsEnabled, this.currentUserId)

      if (plan === null) {
        // Revert to All Cards rather than claiming the board is filtered.
        this.myCardsEnabled = false
      }

      const effectivePlan = plan ?? { mode: 'all' as const }
      this.loadState = 'loading'
      this.errorMessage = ''

      try {
        const cards = await listCards(
          client,
          effectivePlan.mode === 'mine'
            ? { assignee: effectivePlan.assigneeId }
            : undefined,
        )
        this.cards = cards
        this.loadState = 'ready'
      } catch (error) {
        this.cards = []
        this.loadState = 'error'
        this.errorMessage =
          error instanceof ApiError
            ? sanitizeBoardError(error.detail, BOARD_LOAD_ERROR_MESSAGE)
            : BOARD_LOAD_ERROR_MESSAGE
      }
    },
    /**
     * Read-only card selection. Details and comments are fetched through the
     * typed client without touching `cards`, the board order or My Cards, so
     * opening and closing the dialog never reloads or reorders the board.
     */
    async openCardDetails(
      card: Card,
      client: ApiClient = apiClient,
    ): Promise<void> {
      const cardId = card.id
      const requestId = this.detailsRequestId + 1
      this.detailsRequestId = requestId
      this.selectedCard = card
      this.detailsOpen = true
      this.editOpen = false
      this.cardDetailsLoadState = 'loading'
      this.cardDetailsError = ''
      this.mutationRequestId += 1
      this.cardMutationState = 'idle'
      this.cardMutationError = ''
      this.comments = []
      this.commentsLoadState = 'loading'
      this.commentsError = ''

      const isCurrentRequest = () =>
        this.detailsRequestId === requestId && this.detailsOpen

      const loadDetails = async () => {
        try {
          const details = await getCard(client, cardId)

          if (!isCurrentRequest()) {
            return
          }

          this.selectedCard = details
          this.cardDetailsLoadState = 'ready'
        } catch (error) {
          if (!isCurrentRequest()) {
            return
          }

          this.cardDetailsLoadState = 'error'
          this.cardDetailsError = sanitizeRequestError(
            error,
            CARD_DETAILS_LOAD_ERROR_MESSAGE,
          )
        }
      }

      const loadComments = async () => {
        try {
          const comments = await listComments(client, cardId)

          if (!isCurrentRequest()) {
            return
          }

          this.comments = comments
          this.commentsLoadState = 'ready'
        } catch (error) {
          if (!isCurrentRequest()) {
            return
          }

          this.commentsLoadState = 'error'
          this.commentsError = sanitizeRequestError(
            error,
            COMMENTS_LOAD_ERROR_MESSAGE,
          )
        }
      }

      await Promise.all([loadDetails(), loadComments()])
    },
    closeCardDetails(): void {
      // Invalidate any in-flight details/comments/mutation response before clearing.
      this.detailsRequestId += 1
      this.mutationRequestId += 1
      this.detailsOpen = false
      this.editOpen = false
      this.selectedCard = null
      this.cardDetailsLoadState = 'idle'
      this.cardDetailsError = ''
      this.cardMutationState = 'idle'
      this.cardMutationError = ''
      this.comments = []
      this.commentsLoadState = 'idle'
      this.commentsError = ''
    },
    startCardEdit(): void {
      if (!this.selectedCard) {
        return
      }

      this.editOpen = true
      this.cardMutationError = ''
    },
    cancelCardEdit(): void {
      this.editOpen = false
      this.cardMutationError = ''
    },
    async applyCardMutation(
      cardId: number,
      update: UpdateCardRequest,
      fallback: string,
      client: ApiClient,
    ): Promise<boolean> {
      const requestId = this.mutationRequestId + 1
      this.mutationRequestId = requestId
      this.cardMutationState = 'saving'
      this.cardMutationError = ''

      try {
        const updated = await patchCard(client, cardId, update)

        this.cards = this.cards.map((card) =>
          card.id === updated.id ? updated : card,
        )

        if (
          this.detailsOpen &&
          this.selectedCard?.id === updated.id &&
          this.mutationRequestId === requestId
        ) {
          this.selectedCard = updated
        }

        // Refresh with the same My Cards request plan instead of replacing it
        // with an unfiltered load. loadBoard handles its own error state.
        await this.loadBoard(client)

        if (this.mutationRequestId === requestId) {
          this.cardMutationState = 'idle'
        }

        return true
      } catch (error) {
        if (this.mutationRequestId === requestId) {
          this.cardMutationState = 'idle'
          this.cardMutationError = sanitizeMutationError(error, fallback)
        }

        return false
      }
    },
    async saveCardEdit(
      fields: CardEditFields,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      const card = this.selectedCard

      if (!card) {
        return false
      }

      const plan = planCardEdit(fields)

      if (!plan.ok) {
        this.mutationRequestId += 1
        this.cardMutationState = 'idle'
        this.cardMutationError = plan.message
        return false
      }

      const saved = await this.applyCardMutation(
        card.id,
        plan.payload,
        CARD_SAVE_ERROR_MESSAGE,
        client,
      )

      if (saved && this.selectedCard?.id === card.id) {
        this.editOpen = false
      }

      return saved
    },
    async advanceCard(client: ApiClient = apiClient): Promise<boolean> {
      const card = this.selectedCard

      if (!card) {
        return false
      }

      const decision = nextStageAction(this.currentRole, card.status)

      if (decision.terminal) {
        this.mutationRequestId += 1
        this.cardMutationState = 'idle'
        this.cardMutationError = TERMINAL_STAGE_MESSAGE
        return false
      }

      if (decision.blocked || !decision.visible || !decision.nextStatus) {
        this.mutationRequestId += 1
        this.cardMutationState = 'idle'
        this.cardMutationError = decision.message ?? BLOCKED_STAGE_MESSAGE
        return false
      }

      return this.applyCardMutation(
        card.id,
        { status: decision.nextStatus },
        NEXT_STAGE_ERROR_MESSAGE,
        client,
      )
    },
  },
})
