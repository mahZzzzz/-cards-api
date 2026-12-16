import { defineStore } from 'pinia'
import { ApiError, type ApiClient } from '../api/client'
import { listCards } from '../api/cards'
import { apiClient } from '../api/instance'
import {
  groupCardsByStatus,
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
  }),
  getters: {
    groups: (state) => groupCardsByStatus(state.cards),
    hasCards: (state) => state.cards.length > 0,
  },
  actions: {
    /**
     * Read-only board load. The optional client parameter is a seam for tests
     * and future composition; production calls use the shared transport.
     */
    async loadBoard(client: ApiClient = apiClient): Promise<void> {
      this.loadState = 'loading'
      this.errorMessage = ''

      try {
        const cards = await listCards(client)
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
