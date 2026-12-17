<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import type { Card, Comment } from '../board/board'
import type { CardDetailsLoadState } from '../stores/cards'
import {
  assignmentDisplay,
  formatCardDescription,
  formatCardStatus,
  getFocusableElements,
  isBackdropClick,
  isEscapeKey,
  nextFocusIndex,
} from '../board/cardDetails'

withDefaults(
  defineProps<{
    card: Card | null
    detailsLoadState: CardDetailsLoadState
    detailsError: string
    comments: readonly Comment[]
    commentsLoadState: CardDetailsLoadState
    commentsError: string
    viewerId?: number | null
  }>(),
  {
    viewerId: null,
  },
)

const emit = defineEmits<{
  close: []
}>()

const dialogRef = ref<HTMLElement | null>(null)
const closeButtonRef = ref<HTMLButtonElement | null>(null)

function requestClose() {
  emit('close')
}

function onBackdropClick(event: MouseEvent) {
  if (isBackdropClick(event.target, event.currentTarget)) {
    requestClose()
  }
}

function onDocumentKeydown(event: KeyboardEvent) {
  if (isEscapeKey(event.key)) {
    event.preventDefault()
    requestClose()
    return
  }

  if (event.key !== 'Tab') {
    return
  }

  const dialog = dialogRef.value
  if (!dialog) {
    return
  }

  const focusable = getFocusableElements(dialog)
  if (focusable.length === 0) {
    event.preventDefault()
    dialog.focus()
    return
  }

  const activeElement = document.activeElement
  const currentIndex =
    activeElement instanceof HTMLElement
      ? focusable.indexOf(activeElement)
      : -1
  const nextIndex = nextFocusIndex(
    focusable.length,
    currentIndex,
    event.shiftKey,
  )

  event.preventDefault()
  focusable[nextIndex]?.focus()
}

onMounted(() => {
  document.addEventListener('keydown', onDocumentKeydown)
  void nextTick(() => {
    if (closeButtonRef.value) {
      closeButtonRef.value.focus()
    } else {
      dialogRef.value?.focus()
    }
  })
})

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onDocumentKeydown)
})
</script>

<template>
  <div class="modal-backdrop" @click="onBackdropClick">
    <div
      ref="dialogRef"
      class="modal-content card-details-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="card-details-title"
      tabindex="-1"
    >
      <h2 id="card-details-title">Card Details</h2>

      <p
        v-if="
          detailsLoadState === 'idle' || detailsLoadState === 'loading'
        "
        class="modal-state"
        role="status"
      >
        Loading card details...
      </p>
      <p
        v-else-if="detailsLoadState === 'error'"
        class="modal-state board-state-error"
        role="alert"
      >
        {{ detailsError }}
      </p>
      <dl v-else-if="card" class="card-details-fields">
        <div class="card-detail-row">
          <dt>ID</dt>
          <dd>{{ card.id }}</dd>
        </div>
        <div class="card-detail-row">
          <dt>Title</dt>
          <dd dir="auto">{{ card.title }}</dd>
        </div>
        <div class="card-detail-row">
          <dt>Description</dt>
          <dd dir="auto">{{ formatCardDescription(card.description) }}</dd>
        </div>
        <div class="card-detail-row">
          <dt>Status</dt>
          <dd>{{ formatCardStatus(card.status) }}</dd>
        </div>
        <div class="card-detail-row">
          <dt>Assigned to</dt>
          <dd dir="auto">{{ assignmentDisplay(card, viewerId) }}</dd>
        </div>
      </dl>

      <section
        class="comments-section"
        aria-labelledby="card-comments-title"
      >
        <h3 id="card-comments-title">Comments</h3>

        <p
          v-if="
            commentsLoadState === 'idle' ||
            commentsLoadState === 'loading'
          "
          class="modal-state"
          role="status"
        >
          Loading comments...
        </p>
        <p
          v-else-if="commentsLoadState === 'error'"
          class="modal-state board-state-error"
          role="alert"
        >
          {{ commentsError }}
        </p>
        <p
          v-else-if="comments.length === 0"
          class="modal-state"
          role="status"
        >
          No comments yet.
        </p>
        <ul v-else class="comments-list">
          <li
            v-for="comment in comments"
            :key="comment.id"
            class="comment-item"
          >
            <strong dir="auto">{{ comment.author }}</strong>
            <p dir="auto">{{ comment.text }}</p>
          </li>
        </ul>
      </section>

      <div class="modal-actions">
        <button
          ref="closeButtonRef"
          type="button"
          class="modal-close-button"
          @click="requestClose"
        >Close</button>
      </div>
    </div>
  </div>
</template>
