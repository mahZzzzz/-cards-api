<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import {
  ASSISTANT_EMPTY_MESSAGE,
  ASSISTANT_LOADING_MESSAGE,
  ASSISTANT_PENDING_MESSAGE,
  ASSISTANT_PREVIEW_NOTE,
  describeProposal,
} from '../assistant/assistant'
import { useAssistantStore } from '../stores/assistant'

const assistantStore = useAssistantStore()
const { messages, requestState, errorMessage, pendingProposal } =
  storeToRefs(assistantStore)

const prompt = ref('')
const inputRef = ref<HTMLInputElement | null>(null)
const statusRef = ref<HTMLElement | null>(null)

const isLoading = computed(() => requestState.value === 'loading')
const hasError = computed(
  () => requestState.value === 'error' || Boolean(errorMessage.value),
)
const proposalDescription = computed(() =>
  pendingProposal.value ? describeProposal(pendingProposal.value) : '',
)
const statusText = computed(() => {
  if (isLoading.value) {
    return ASSISTANT_LOADING_MESSAGE
  }

  if (hasError.value) {
    return `Error: ${errorMessage.value}`
  }

  if (pendingProposal.value) {
    return ASSISTANT_PENDING_MESSAGE
  }

  return ''
})

watch(hasError, (value) => {
  if (value) {
    void nextTick(() => statusRef.value?.focus())
  }
})

watch(isLoading, (value, wasLoading) => {
  if (wasLoading && !value && !hasError.value) {
    void nextTick(() => inputRef.value?.focus())
  }
})

function submitPrompt() {
  if (isLoading.value) {
    return
  }

  const question = prompt.value.trim()

  if (!question) {
    return
  }

  prompt.value = ''
  void assistantStore.submitPrompt(question)
}
</script>

<template>
  <section
    id="assistant-section"
    class="assistant-section"
    aria-labelledby="assistant-title"
    :aria-busy="isLoading ? 'true' : undefined"
  >
    <h2 id="assistant-title">Cards Board Assistant</h2>

    <p>Ask questions about your project cards.</p>

    <div
      id="assistant-messages"
      class="assistant-messages"
      role="log"
      aria-live="polite"
      aria-label="Assistant conversation"
    >
      <p
        v-if="messages.length === 0"
        class="assistant-empty-state"
        role="status"
      >
        {{ ASSISTANT_EMPTY_MESSAGE }}
      </p>

      <div
        v-for="message in messages"
        :key="message.id"
        :class="`assistant-message ${message.sender}`"
        dir="auto"
      >
        {{ message.text }}
      </div>

      <aside
        v-if="pendingProposal"
        class="assistant-proposal"
        role="note"
        aria-labelledby="assistant-proposal-title"
      >
        <h4 id="assistant-proposal-title">Proposed change</h4>
        <p dir="auto">{{ proposalDescription }}</p>
        <p class="assistant-proposal-note" dir="auto">
          {{ ASSISTANT_PREVIEW_NOTE }}
        </p>
      </aside>
    </div>

    <form id="assistant-chat-form" @submit.prevent="submitPrompt">
      <label for="assistant-input">Your message</label>

      <div class="assistant-input-row">
        <input
          id="assistant-input"
          ref="inputRef"
          v-model="prompt"
          type="text"
          dir="auto"
          placeholder="Ask about your board..."
          maxlength="4000"
          required
          :disabled="isLoading"
        />

        <button id="assistant-send-btn" type="submit" :disabled="isLoading">Send</button>
      </div>
    </form>

    <p
      id="assistant-status"
      ref="statusRef"
      class="assistant-status"
      :class="{ 'board-state-error': hasError }"
      :role="hasError ? 'alert' : 'status'"
      :aria-live="hasError ? undefined : 'polite'"
      :tabindex="hasError ? -1 : undefined"
    >
      {{ statusText }}
    </p>
  </section>
</template>
