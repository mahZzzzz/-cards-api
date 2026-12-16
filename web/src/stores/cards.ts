import { defineStore } from 'pinia'
import { ApiError, type ApiClient } from '../api/client'
import { listCards } from '../api/cards'
import { apiClient } from '../api/instance'
import {
  groupCardsByStatus,
  MY_CARDS_UNAVAILABLE_MESSAGE,
  myCardsStatusMessage,
  normalizeUserId,
  planCardsRequest,
  sanitizeBoardError,
  type Card,
} from '../board/board'

export type BoardLoadState = 'idle' | 'loading' | 'ready' | 'error'

export const BOARD_LOAD_ERROR_MESSAGE = 'Could not load the cards board.'

export const useCardsStore = defineStore('cards', {
  state: () => ({
    cards: [] as Card[],
    loadState: 'idle' as BoardLoadState,
    errorMessage: '',
    myCardsEnabled: false,
    currentUserId: null as number | null,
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
  },
})
