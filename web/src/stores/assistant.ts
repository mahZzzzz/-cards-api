import { defineStore } from 'pinia'
import type { ApiClient } from '../api/client'
import { chatWithAssistant } from '../api/assistant'
import { apiClient } from '../api/instance'
import {
  ASSISTANT_CANCELLED_MESSAGE,
  ASSISTANT_CONFIRMED_MESSAGE,
  ASSISTANT_CONFIRMED_STATUS_MESSAGE,
  ASSISTANT_CONFIRM_ERROR_MESSAGE,
  ASSISTANT_ERROR_MESSAGE,
  executeProposalConfirmation,
  mapAssistantReply,
  normalizeAssistantPrompt,
  planProposalConfirmation,
  sanitizeAssistantError,
  type AssistantProposal,
} from '../assistant/assistant'
import { useCardsStore } from './cards'

export type AssistantRequestState = 'idle' | 'loading' | 'error'
export type AssistantProposalState = 'idle' | 'confirming'

export interface AssistantMessage {
  readonly id: number
  readonly sender: 'user' | 'bot'
  readonly text: string
}

export const useAssistantStore = defineStore('assistant', {
  state: () => ({
    messages: [] as AssistantMessage[],
    requestState: 'idle' as AssistantRequestState,
    errorMessage: '',
    pendingProposal: null as AssistantProposal | null,
    proposalState: 'idle' as AssistantProposalState,
    proposalError: '',
    noticeMessage: '',
    proposalVersion: 0,
    nextMessageId: 0,
    requestId: 0,
  }),
  getters: {
    isLoading: (state): boolean => state.requestState === 'loading',
    hasMessages: (state): boolean => state.messages.length > 0,
    hasPendingProposal: (state): boolean => state.pendingProposal !== null,
    isConfirmingProposal: (state): boolean =>
      state.proposalState === 'confirming',
  },
  actions: {
    appendBotMessage(text: string): void {
      this.messages = [
        ...this.messages,
        { id: this.nextMessageId, sender: 'bot', text },
      ]
      this.nextMessageId += 1
    },
    /**
     * Submit a prompt through POST /assistant/chat and store the reply plus at
     * most one read-only pending proposal. A new prompt supersedes and
     * invalidates any earlier proposal reference before the request starts,
     * so an earlier proposal can never be applied later. Prompt submission is
     * refused while an explicit confirmation is in flight.
     */
    async submitPrompt(
      input: unknown,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      if (this.requestState === 'loading' || this.proposalState === 'confirming') {
        return false
      }

      const prompt = normalizeAssistantPrompt(input)

      if (!prompt) {
        return false
      }

      const requestId = this.requestId + 1
      this.requestId = requestId
      this.requestState = 'loading'
      this.errorMessage = ''
      this.proposalVersion += 1
      this.pendingProposal = null
      this.proposalState = 'idle'
      this.proposalError = ''
      this.noticeMessage = ''

      this.messages = [
        ...this.messages,
        { id: this.nextMessageId, sender: 'user', text: prompt },
      ]
      this.nextMessageId += 1

      try {
        const response = await chatWithAssistant(client, { message: prompt })

        if (this.requestId !== requestId) {
          return false
        }

        const mapped = mapAssistantReply(response)
        this.messages = [
          ...this.messages,
          { id: this.nextMessageId, sender: 'bot', text: mapped.reply },
        ]
        this.nextMessageId += 1
        this.pendingProposal = mapped.proposal
        if (mapped.proposal) {
          this.proposalVersion += 1
        }
        this.requestState = 'idle'
        return true
      } catch (error) {
        if (this.requestId !== requestId) {
          return false
        }

        this.errorMessage = sanitizeAssistantError(error)
        this.messages = [
          ...this.messages,
          {
            id: this.nextMessageId,
            sender: 'bot',
            text: ASSISTANT_ERROR_MESSAGE,
          },
        ]
        this.nextMessageId += 1
        this.proposalVersion += 1
        this.pendingProposal = null
        this.proposalState = 'idle'
        this.proposalError = ''
        this.noticeMessage = ''
        this.requestState = 'error'
        return false
      }
    },
    /**
     * Apply the single pending proposal only after an explicit Confirm action.
     * A concurrent/superseded confirmation is rejected before any request, a
     * saving guard blocks duplicate submissions, and the preview stays pending
     * on failure so the user can retry or cancel. On success the proposal is
     * cleared and the board is refreshed with its active filter intact.
     */
    async confirmProposal(client: ApiClient = apiClient): Promise<boolean> {
      if (this.proposalState === 'confirming' || this.requestState === 'loading') {
        return false
      }

      const proposal = this.pendingProposal

      if (!proposal) {
        return false
      }

      const proposalVersion = this.proposalVersion
      const plan = planProposalConfirmation(proposal)

      if (!plan.ok) {
        if (
          this.pendingProposal === proposal &&
          this.proposalVersion === proposalVersion
        ) {
          this.proposalError = plan.message
          this.noticeMessage = ''
        }
        return false
      }

      this.proposalState = 'confirming'
      this.proposalError = ''
      this.noticeMessage = ''

      try {
        await executeProposalConfirmation(plan, client)
      } catch (error) {
        if (
          this.pendingProposal === proposal &&
          this.proposalVersion === proposalVersion
        ) {
          this.proposalState = 'idle'
          this.proposalError = sanitizeAssistantError(
            error,
            ASSISTANT_CONFIRM_ERROR_MESSAGE,
          )
        }

        return false
      }

      if (
        this.pendingProposal !== proposal ||
        this.proposalVersion !== proposalVersion
      ) {
        return false
      }

      this.proposalVersion += 1
      this.pendingProposal = null
      this.proposalState = 'idle'
      this.proposalError = ''
      this.noticeMessage = ASSISTANT_CONFIRMED_STATUS_MESSAGE
      this.appendBotMessage(ASSISTANT_CONFIRMED_MESSAGE)

      // Reuse the cards store's active All Cards / My Cards request plan.
      await useCardsStore().loadBoard(client)
      return true
    },
    /**
     * Discard the pending proposal locally without sending any card request.
     * Cancellation is ignored while a confirmation request is in flight.
     */
    cancelProposal(): boolean {
      if (this.proposalState === 'confirming' || !this.pendingProposal) {
        return false
      }

      this.proposalVersion += 1
      this.pendingProposal = null
      this.proposalState = 'idle'
      this.proposalError = ''
      this.noticeMessage = ASSISTANT_CANCELLED_MESSAGE
      this.appendBotMessage(ASSISTANT_CANCELLED_MESSAGE)
      return true
    },
  },
})
