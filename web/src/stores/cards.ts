import { defineStore } from 'pinia'
import { ApiError, type ApiClient } from '../api/client'
import { getCard, listCards, listComments } from '../api/cards'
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

export type BoardLoadState = 'idle' | 'loading' | 'ready' | 'error'
export type CardDetailsLoadState = BoardLoadState

export const BOARD_LOAD_ERROR_MESSAGE = 'Could not load the cards board.'
export const CARD_DETAILS_LOAD_ERROR_MESSAGE = 'Could not load card details.'
export const COMMENTS_LOAD_ERROR_MESSAGE = 'Could not load comments.'

function sanitizeRequestError(error: unknown, fallback: string): string {
  return error instanceof ApiError
    ? sanitizeBoardError(error.detail, fallback)
    : fallback
}

export const useCardsStore = defineStore('cards', {
  state: () => ({
    cards: [] as Card[],
    loadState: 'idle' as BoardLoadState,
    errorMessage: '',
    myCardsEnabled: false,
    currentUserId: null as number | null,
    selectedCard: null as Card | null,
    detailsOpen: false,
    cardDetailsLoadState: 'idle' as CardDetailsLoadState,
    cardDetailsError: '',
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
      this.cardDetailsLoadState = 'loading'
      this.cardDetailsError = ''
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
      // Invalidate any in-flight details/comments response before clearing.
      this.detailsRequestId += 1
      this.detailsOpen = false
      this.selectedCard = null
      this.cardDetailsLoadState = 'idle'
      this.cardDetailsError = ''
      this.comments = []
      this.commentsLoadState = 'idle'
      this.commentsError = ''
    },
  },
})
