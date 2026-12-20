<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import {
  ASSISTANT_CONFIRMING_MESSAGE,
  ASSISTANT_CONFIRM_AMBIGUOUS_MESSAGE,
  ASSISTANT_CONFIRM_ERROR_MESSAGE,
  ASSISTANT_EMPTY_MESSAGE,
  ASSISTANT_LOADING_MESSAGE,
  ASSISTANT_PENDING_MESSAGE,
  ASSISTANT_PREVIEW_NOTE,
  describeProposal,
} from '../assistant/assistant'
import { useAssistantStore } from '../stores/assistant'

const assistantStore = useAssistantStore()
const {
  messages,
  requestState,
  errorMessage,
  pendingProposal,
  proposalState,
  proposalError,
  proposalAmbiguous,
  proposalAmbiguityAcknowledged,
  noticeMessage,
} = storeToRefs(assistantStore)

const prompt = ref('')
const inputRef = ref<HTMLInputElement | null>(null)
const statusRef = ref<HTMLElement | null>(null)

const isLoading = computed(() => requestState.value === 'loading')
const isConfirming = computed(() => proposalState.value === 'confirming')
const isBusy = computed(() => isLoading.value || isConfirming.value)
const hasError = computed(
  () => requestState.value === 'error' || Boolean(errorMessage.value),
)
const hasProposalError = computed(() => Boolean(proposalError.value))
const needsProposalAcknowledgement = computed(
  () => proposalAmbiguous.value && !proposalAmbiguityAcknowledged.value,
)
const hasStatusError = computed(
  () => hasError.value || hasProposalError.value,
)
const proposalDescription = computed(() =>
  pendingProposal.value ? describeProposal(pendingProposal.value) : '',
)
const proposalErrorText = computed(() => {
  if (!proposalError.value) {
    return ''
  }

  return proposalError.value === ASSISTANT_CONFIRM_ERROR_MESSAGE ||
    proposalError.value === ASSISTANT_CONFIRM_AMBIGUOUS_MESSAGE
    ? proposalError.value
    : `Could not apply the change: ${proposalError.value}`
})
const statusText = computed(() => {
  if (isLoading.value) {
    return ASSISTANT_LOADING_MESSAGE
  }

  if (isConfirming.value) {
    return ASSISTANT_CONFIRMING_MESSAGE
  }

  if (hasError.value) {
    return `Error: ${errorMessage.value}`
  }

  if (hasProposalError.value) {
    return proposalErrorText.value
  }

  if (noticeMessage.value) {
    return noticeMessage.value
  }

  if (pendingProposal.value) {
    return ASSISTANT_PENDING_MESSAGE
  }

  return ''
})

watch(hasStatusError, (value) => {
  if (value) {
    void nextTick(() => statusRef.value?.focus())
  }
})

watch(isLoading, (value, wasLoading) => {
  if (wasLoading && !value && !hasStatusError.value) {
    void nextTick(() => inputRef.value?.focus())
  }
})

watch(isConfirming, (value, wasConfirming) => {
  if (
    wasConfirming &&
    !value &&
    !hasProposalError.value &&
    !pendingProposal.value
  ) {
    void nextTick(() => inputRef.value?.focus())
  }
})

function submitPrompt() {
  if (isBusy.value) {
    return
  }

  const question = prompt.value.trim()

  if (!question) {
    return
  }

  prompt.value = ''
  void assistantStore.submitPrompt(question)
}

function confirmProposal() {
  if (isBusy.value || needsProposalAcknowledgement.value) {
    return
  }

  void assistantStore.confirmProposal()
}

function acknowledgeProposalAmbiguity(event: Event) {
  assistantStore.acknowledgeProposalAmbiguity(
    (event.target as HTMLInputElement).checked,
  )
}

function cancelProposal() {
  if (isConfirming.value) {
    return
  }

  if (assistantStore.cancelProposal()) {
    void nextTick(() => inputRef.value?.focus())
  }
}
</script>

<template>
  <section
    id="assistant-section"
    class="assistant-section"
    aria-labelledby="assistant-title"
    :aria-busy="isBusy ? 'true' : undefined"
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
        :aria-busy="isConfirming ? 'true' : undefined"
      >
        <h4 id="assistant-proposal-title">Proposed change</h4>
        <p dir="auto">{{ proposalDescription }}</p>
        <p class="assistant-proposal-note" dir="auto">
          {{ ASSISTANT_PREVIEW_NOTE }}
        </p>
        <label
          v-if="proposalAmbiguous"
          class="ambiguous-ack"
          for="assistant-ambiguous-ack"
        >
          <input
            id="assistant-ambiguous-ack"
            type="checkbox"
            :checked="proposalAmbiguityAcknowledged"
            :disabled="isBusy"
            @change="acknowledgeProposalAmbiguity"
          />
          I understand the change may already be applied and want to try again
        </label>
        <div
          class="assistant-proposal-actions"
          role="group"
          aria-label="Proposal actions"
        >
          <button
            id="assistant-confirm-btn"
            type="button"
            :disabled="isBusy || needsProposalAcknowledgement"
            @click="confirmProposal"
          >Confirm</button>
          <button
            id="assistant-cancel-btn"
            class="secondary"
            type="button"
            :disabled="isConfirming"
            @click="cancelProposal"
          >Cancel</button>
        </div>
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
          :disabled="isBusy"
        />

        <button id="assistant-send-btn" type="submit" :disabled="isBusy">Send</button>
      </div>
    </form>

    <p
      id="assistant-status"
      ref="statusRef"
      class="assistant-status"
      :class="{ 'board-state-error': hasStatusError }"
      :role="hasStatusError ? 'alert' : 'status'"
      :aria-live="hasStatusError ? undefined : 'polite'"
      :tabindex="hasStatusError ? -1 : undefined"
      dir="auto"
    >
      {{ statusText }}
    </p>
  </section>
</template>
