import { defineStore } from 'pinia'
import type { ApiClient } from '../api/client'
import { chatWithAssistant } from '../api/assistant'
import { apiClient } from '../api/instance'
import {
  ASSISTANT_ERROR_MESSAGE,
  mapAssistantReply,
  normalizeAssistantPrompt,
  sanitizeAssistantError,
  type AssistantProposal,
} from '../assistant/assistant'

export type AssistantRequestState = 'idle' | 'loading' | 'error'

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
    nextMessageId: 0,
    requestId: 0,
  }),
  getters: {
    isLoading: (state): boolean => state.requestState === 'loading',
    hasMessages: (state): boolean => state.messages.length > 0,
    hasPendingProposal: (state): boolean => state.pendingProposal !== null,
  },
  actions: {
    /**
     * Submit a prompt through POST /assistant/chat and store the reply plus at
     * most one read-only pending proposal. No confirmation, cancellation or
     * card mutation call exists in this slice. A new prompt supersedes any
     * earlier proposal reference before the request starts, so an earlier
     * proposal can never be applied later.
     */
    async submitPrompt(
      input: unknown,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      if (this.requestState === 'loading') {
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
      this.pendingProposal = null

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
        this.pendingProposal = null
        this.requestState = 'error'
        return false
      }
    },
  },
})
