<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Card, Comment } from '../board/board'
import type { CardDetailsLoadState, CardMutationState } from '../stores/cards'
import {
  assignmentDisplay,
  canDeleteCards,
  CARD_DESCRIPTION_MAX_LENGTH,
  CARD_TITLE_MAX_LENGTH,
  COMMENT_MAX_LENGTH,
  confirmCardDelete,
  formatCardDescription,
  formatCardStatus,
  getFocusableElements,
  isBackdropClick,
  isEscapeKey,
  nextFocusIndex,
  nextStageAction,
  type AssignmentSaveInput,
  type CardEditFields,
  type UserRole,
} from '../board/cardDetails'

const props = withDefaults(
  defineProps<{
    card: Card | null
    detailsLoadState: CardDetailsLoadState
    detailsError: string
    editOpen?: boolean
    mutationState?: CardMutationState
    mutationError?: string
    comments: readonly Comment[]
    commentsLoadState: CardDetailsLoadState
    commentsError: string
    commentMutationState?: CardMutationState
    commentMutationError?: string
    commentMutationAmbiguous?: boolean
    commentAmbiguityAcknowledged?: boolean
    viewerId?: number | null
    viewerRole?: UserRole | null
  }>(),
  {
    editOpen: false,
    mutationState: 'idle',
    mutationError: '',
    commentMutationState: 'idle',
    commentMutationError: '',
    commentMutationAmbiguous: false,
    commentAmbiguityAcknowledged: false,
    viewerId: null,
    viewerRole: null,
  },
)

const emit = defineEmits<{
  close: []
  startEdit: []
  cancelEdit: []
  saveEdit: [fields: CardEditFields]
  nextStage: []
  saveAssignment: [fields: AssignmentSaveInput]
  assignToMe: []
  removeAssignment: []
  addComment: [text: string]
  acknowledgeCommentAmbiguity: [acknowledged: boolean]
  delete: []
}>()

const dialogRef = ref<HTMLElement | null>(null)
const closeButtonRef = ref<HTMLButtonElement | null>(null)
const editButtonRef = ref<HTMLButtonElement | null>(null)
const editTitleRef = ref<HTMLInputElement | null>(null)
const mutationErrorRef = ref<HTMLElement | null>(null)
const commentMutationErrorRef = ref<HTMLElement | null>(null)
let lastActionElement: HTMLElement | null = null
let lastCommentActionElement: HTMLElement | null = null
const editTitle = ref('')
const editDescription = ref('')
const assigneeText = ref('')
const assigneeId = ref('')
const commentText = ref('')

watch(
  [() => props.editOpen, () => props.card],
  ([open, card]) => {
    if (open && card) {
      editTitle.value = card.title
      editDescription.value = card.description
    }
  },
  { immediate: true },
)

watch(
  () => props.card,
  (card) => {
    assigneeText.value = card?.assignee ?? ''
    assigneeId.value =
      card?.assignee_id === null || card?.assignee_id === undefined
        ? ''
        : String(card.assignee_id)
  },
  { immediate: true },
)

watch(
  () => props.commentMutationState,
  (state, previousState) => {
    if (
      previousState === 'saving' &&
      state === 'idle' &&
      !props.commentMutationError
    ) {
      commentText.value = ''
    }
  },
)

watch(
  () => props.editOpen,
  (open, wasOpen) => {
    if (open && !wasOpen && props.card) {
      void nextTick(() => editTitleRef.value?.focus())
      return
    }

    if (!open && wasOpen && props.card) {
      void nextTick(() => {
        if (editButtonRef.value?.isConnected) {
          editButtonRef.value.focus()
        }
      })
    }
  },
)

watch(
  () => props.mutationError,
  (message) => {
    if (message) {
      void nextTick(() => mutationErrorRef.value?.focus())
    }
  },
)

watch(
  () => props.commentMutationError,
  (message) => {
    if (message) {
      void nextTick(() => commentMutationErrorRef.value?.focus())
    }
  },
)

watch(
  () => props.mutationState,
  (state, previousState) => {
    if (
      previousState !== 'saving' ||
      state !== 'idle' ||
      props.mutationError
    ) {
      return
    }

    const target = lastActionElement
    lastActionElement = null
    if (!target) {
      return
    }

    void nextTick(() => {
      if (
        target.isConnected &&
        dialogRef.value?.contains(target) &&
        !(target as HTMLButtonElement).disabled
      ) {
        target.focus()
      } else if (!props.editOpen && closeButtonRef.value?.isConnected) {
        closeButtonRef.value.focus()
      }
    })
  },
)

watch(
  () => props.commentMutationState,
  (state, previousState) => {
    if (
      previousState !== 'saving' ||
      state !== 'idle' ||
      props.commentMutationError
    ) {
      return
    }

    const target = lastCommentActionElement
    lastCommentActionElement = null
    if (!target) {
      return
    }

    void nextTick(() => {
      if (
        target.isConnected &&
        dialogRef.value?.contains(target) &&
        !(target as HTMLButtonElement).disabled
      ) {
        target.focus()
      } else if (closeButtonRef.value?.isConnected) {
        closeButtonRef.value.focus()
      }
    })
  },
)

const isSaving = computed(() => props.mutationState === 'saving')
const isCommentSaving = computed(() => props.commentMutationState === 'saving')
const isBusy = computed(() => isSaving.value || isCommentSaving.value)

// Disabling the focused save/action button drops focus to <body>. Keep focus
// inside the open dialog while a mutation is in flight so the trap remains
// active; completion/error watchers below then place focus on a useful target.
watch(isBusy, (busy, wasBusy) => {
  if (busy && !wasBusy) {
    void nextTick(() => dialogRef.value?.focus())
  }
})

function rememberDialogsFocus(): HTMLElement | null {
  const activeElement =
    typeof document !== 'undefined' ? document.activeElement : null
  return activeElement instanceof HTMLElement &&
    dialogRef.value?.contains(activeElement)
    ? activeElement
    : null
}
const needsCommentAcknowledgement = computed(
  () =>
    props.commentMutationAmbiguous && !props.commentAmbiguityAcknowledged,
)
const assignmentDisplayText = computed(() =>
  assignmentDisplay(props.card, props.viewerId),
)

const nextStageDecision = computed(() =>
  props.card ? nextStageAction(props.viewerRole, props.card.status) : null,
)

const showEdit = computed(
  () =>
    props.detailsLoadState === 'ready' &&
    props.card !== null &&
    !props.editOpen,
)

const showNextStage = computed(
  () =>
    props.detailsLoadState === 'ready' &&
    props.card !== null &&
    !props.editOpen &&
    nextStageDecision.value?.visible === true,
)

const showAssignment = computed(
  () =>
    props.detailsLoadState === 'ready' &&
    props.card !== null &&
    !props.editOpen,
)

const showDelete = computed(
  () =>
    props.detailsLoadState === 'ready' &&
    props.card !== null &&
    !props.editOpen &&
    canDeleteCards(props.viewerRole),
)

const nextStageTitle = computed(
  () => nextStageDecision.value?.message ?? undefined,
)

function submitEdit() {
  if (isSaving.value) {
    return
  }

  lastActionElement = null
  emit('saveEdit', {
    title: editTitle.value,
    description: editDescription.value,
  })
}

function requestNextStage() {
  if (isSaving.value) {
    return
  }

  lastActionElement = rememberDialogsFocus()
  emit('nextStage')
}

function submitAssignment() {
  if (isSaving.value) {
    return
  }

  lastActionElement = rememberDialogsFocus()
  emit('saveAssignment', {
    text: assigneeText.value,
    accountIdRaw: assigneeId.value,
    originalText: props.card?.assignee ?? '',
    originalAccountId: props.card?.assignee_id ?? null,
  })
}

function requestAssignToMe() {
  if (isSaving.value) {
    return
  }

  lastActionElement = rememberDialogsFocus()
  emit('assignToMe')
}

function requestRemoveAssignment() {
  if (isSaving.value) {
    return
  }

  lastActionElement = rememberDialogsFocus()
  emit('removeAssignment')
}

function submitComment() {
  if (isCommentSaving.value || needsCommentAcknowledgement.value) {
    return
  }

  lastCommentActionElement = rememberDialogsFocus()
  emit('addComment', commentText.value)
}

function acknowledgeCommentAmbiguity(event: Event) {
  emit(
    'acknowledgeCommentAmbiguity',
    (event.target as HTMLInputElement).checked,
  )
}

function requestDelete() {
  if (isSaving.value || !showDelete.value) {
    return
  }

  const browserConfirm =
    typeof window !== 'undefined' && typeof window.confirm === 'function'
      ? (message: string) => window.confirm(message)
      : typeof globalThis.confirm === 'function'
        ? (message: string) => globalThis.confirm(message)
        : null

  if (!confirmCardDelete(browserConfirm)) {
    return
  }

  emit('delete')
}

function requestClose() {
  if (isBusy.value) {
    return
  }

  emit('close')
}

function onBackdropClick(event: MouseEvent) {
  if (!isBackdropClick(event.target, event.currentTarget)) {
    return
  }

  if (isBusy.value) {
    // Clicking the non-focusable backdrop blurs the dialog even when the close
    // request is refused; restore focus so the modal trap stays active.
    dialogRef.value?.focus()
    return
  }

  requestClose()
}

function onDocumentKeydown(event: KeyboardEvent) {
  if (isEscapeKey(event.key)) {
    if (isBusy.value) {
      return
    }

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
        dir="auto"
      >
        {{ detailsError }}
      </p>
      <form
        v-else-if="card && editOpen"
        class="card-edit-form"
        @submit.prevent="submitEdit"
      >
        <label for="edit-card-title">Title</label>
        <input
          id="edit-card-title"
          ref="editTitleRef"
          v-model="editTitle"
          type="text"
          dir="auto"
          :maxlength="CARD_TITLE_MAX_LENGTH"
          required
          :disabled="isSaving"
        />

        <label for="edit-card-description">Description</label>
        <textarea
          id="edit-card-description"
          v-model="editDescription"
          dir="auto"
          rows="4"
          :maxlength="CARD_DESCRIPTION_MAX_LENGTH"
          :disabled="isSaving"
        ></textarea>

        <div class="modal-actions">
          <button
            type="button"
            class="modal-close-button"
            :disabled="isSaving"
            @click="emit('cancelEdit')"
          >Cancel</button>
          <button
            type="submit"
            class="modal-close-button modal-primary-button"
            :disabled="isSaving"
          >{{ isSaving ? 'Saving...' : 'Save Changes' }}</button>
        </div>
      </form>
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
          <dd dir="auto">{{ assignmentDisplayText }}</dd>
        </div>
      </dl>
      <section
        v-if="showAssignment && card"
        class="assignment-section"
        aria-labelledby="card-assignment-title"
      >
        <h3 id="card-assignment-title">Card Assignment</h3>
        <p class="assignment-hint">
          Use one form at a time: a free-text name or a numeric account ID.
          Setting one clears the other.
        </p>

        <label for="assignee-input">Assign by name (free text):</label>
        <input
          id="assignee-input"
          v-model="assigneeText"
          type="text"
          dir="auto"
          maxlength="100"
          placeholder="Enter a person's name"
          :disabled="isSaving"
        />

        <label for="assignee-id-input">Assign by account ID:</label>
        <input
          id="assignee-id-input"
          v-model="assigneeId"
          type="number"
          min="1"
          step="1"
          placeholder="Account ID, e.g. 4"
          :disabled="isSaving"
        />

        <div class="assignment-actions">
          <button
            id="save-assignee-btn"
            type="button"
            class="modal-close-button modal-primary-button"
            :disabled="isSaving"
            @click="submitAssignment"
          >Save Assignment</button>
          <button
            id="assign-me-btn"
            type="button"
            class="modal-close-button"
            :disabled="isSaving"
            @click="requestAssignToMe"
          >Assign to me</button>
          <button
            id="remove-assignee-btn"
            type="button"
            class="modal-close-button"
            :disabled="isSaving"
            @click="requestRemoveAssignment"
          >Remove Assignment</button>
        </div>
      </section>

      <p
        v-if="mutationError"
        ref="mutationErrorRef"
        class="modal-state board-state-error card-mutation-error"
        role="alert"
        tabindex="-1"
        dir="auto"
      >
        {{ mutationError }}
      </p>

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
          dir="auto"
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

        <form class="comment-form" @submit.prevent="submitComment">
          <label for="comment-text">Comment</label>
          <textarea
            id="comment-text"
            v-model="commentText"
            dir="auto"
            placeholder="Write a comment..."
            required
            :maxlength="COMMENT_MAX_LENGTH"
            :disabled="isCommentSaving"
          ></textarea>
          <p
            v-if="commentMutationError"
            ref="commentMutationErrorRef"
            class="modal-state board-state-error card-mutation-error"
            role="alert"
            tabindex="-1"
            dir="auto"
          >
            {{ commentMutationError }}
          </p>
          <label
            v-if="commentMutationAmbiguous"
            class="ambiguous-ack"
            for="comment-ambiguous-ack"
          >
            <input
              id="comment-ambiguous-ack"
              type="checkbox"
              :checked="commentAmbiguityAcknowledged"
              :disabled="isCommentSaving"
              @change="acknowledgeCommentAmbiguity"
            />
            I understand the comment may already exist and want to try again
          </label>
          <div class="comment-actions">
            <button
              id="add-comment-btn"
              type="submit"
              class="modal-close-button modal-primary-button"
              :disabled="isCommentSaving || needsCommentAcknowledgement"
            >{{ isCommentSaving ? 'Adding...' : 'Add Comment' }}</button>
          </div>
        </form>
      </section>

      <div class="modal-actions">
        <button
          v-if="showEdit"
          ref="editButtonRef"
          type="button"
          class="modal-close-button modal-action-button"
          :disabled="isSaving"
          @click="emit('startEdit')"
        >Edit</button>
        <button
          v-if="showNextStage"
          type="button"
          class="modal-close-button modal-action-button"
          :title="nextStageTitle"
          :disabled="isSaving"
          @click="requestNextStage"
        >Next Stage</button>
        <button
          v-if="showDelete"
          id="delete-card-btn"
          type="button"
          class="modal-close-button modal-action-button modal-danger-button"
          :disabled="isSaving"
          @click="requestDelete"
        >Delete</button>
        <button
          ref="closeButtonRef"
          type="button"
          class="modal-close-button"
          :disabled="isBusy"
          @click="requestClose"
        >Close</button>
      </div>
    </div>
  </div>
</template>
