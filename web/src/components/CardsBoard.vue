<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import BoardColumn from './BoardColumn.vue'
import CardCreateModal from './CardCreateModal.vue'
import CardDetailsModal from './CardDetailsModal.vue'
import { useCardsStore } from '../stores/cards'
import { useAuthStore } from '../stores/auth'
import type { Card } from '../board/board'
import type { CardCreateFields } from '../board/cardCreate'
import type {
  AssignmentSaveInput,
  CardEditFields,
  UserRole,
} from '../board/cardDetails'

const props = defineProps<{
  /**
   * Optional explicit identity override for isolated tests/hosts. In normal
   * operation the verified id and role come from the Pinia auth session.
   */
  currentUserId?: number | null
  currentRole?: UserRole | null
}>()

const cardsStore = useCardsStore()
const authStore = useAuthStore()
const { currentUserId: sessionUserId, currentRole: sessionRole } =
  storeToRefs(authStore)

const effectiveUserId = computed(() =>
  props.currentUserId !== undefined
    ? props.currentUserId
    : sessionUserId.value,
)

const effectiveRole = computed(() =>
  props.currentRole !== undefined ? props.currentRole : sessionRole.value,
)
const {
  groups,
  loadState,
  errorMessage,
  myCardsEnabled,
  canUseMyCards,
  filterNotice,
  selectedCard,
  detailsOpen,
  editOpen,
  cardDetailsLoadState,
  cardDetailsError,
  cardMutationState,
  cardMutationError,
  createOpen,
  createMutationState,
  createError,
  createErrorField,
  createAmbiguous,
  createAmbiguityAcknowledged,
  createSuccessMessage,
  comments,
  commentsLoadState,
  commentsError,
  commentMutationState,
  commentMutationError,
  commentAmbiguous,
  commentAmbiguityAcknowledged,
} = storeToRefs(cardsStore)

const myCardsDescriptionId = 'my-cards-status'
const createCardButtonRef = ref<HTMLButtonElement | null>(null)
let lastTriggerElement: HTMLElement | null = null
let lastSelectedCardId: number | null = null

watch(createOpen, (open, wasOpen) => {
  if (wasOpen && !open) {
    void nextTick(() => createCardButtonRef.value?.focus())
  }
})

// The auth session is the single source of truth for identity. Re-sync the
// cards-store mirror whenever the session epoch changes too: bindAuthSessionReset
// clears the mirror synchronously on login hydration/user switches, even when
// the deduplicated role or user id value itself did not change.
watch(
  [effectiveUserId, () => authStore.sessionEpoch],
  ([userId]) => {
    const wasFiltered = cardsStore.myCardsEnabled
    const previousUserId = cardsStore.currentUserId
    cardsStore.setCurrentUserId(userId)

    if (
      wasFiltered &&
      (!cardsStore.myCardsEnabled ||
        cardsStore.currentUserId !== previousUserId)
    ) {
      void cardsStore.loadBoard()
    }
  },
  { immediate: true },
)

watch(
  [effectiveRole, () => authStore.sessionEpoch],
  ([role]) => {
    cardsStore.setCurrentRole(role)
  },
  { immediate: true },
)

// Load once per authenticated token. `/auth/me` hydration enriches the same
// session's verified identity without changing the bearer token or
// sessionEpoch, so it must not trigger a second board request. Session reset
// still clears the stores via bindAuthSessionReset, and a different token
// while the board remains mounted loads that session's board once.
watch(
  () => authStore.token,
  (token, previousToken) => {
    if (token && token !== previousToken) {
      void cardsStore.loadBoard()
    }
  },
)

function openCreateCard() {
  cardsStore.openCreateCard()
}

function closeCreateCard() {
  cardsStore.closeCreateCard()
}

function onCreateCard(fields: CardCreateFields) {
  void cardsStore.createCard(fields)
}

function onAcknowledgeCreateAmbiguity(acknowledged: boolean) {
  cardsStore.acknowledgeCreateAmbiguity(acknowledged)
}

function onAcknowledgeCommentAmbiguity(acknowledged: boolean) {
  cardsStore.acknowledgeCommentAmbiguity(acknowledged)
}

function onMyCardsChange(event: Event) {
  const input = event.target as HTMLInputElement
  void cardsStore.setMyCardsEnabled(input.checked).then(() => {
    input.checked = cardsStore.myCardsEnabled
  })
}

function onCardSelect(card: Card, trigger: HTMLElement | null) {
  lastSelectedCardId = card.id
  lastTriggerElement =
    trigger ??
    (typeof document !== 'undefined' &&
    document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null)
  void cardsStore.openCardDetails(card)
}

function restoreDetailsFocus() {
  const cardId = lastSelectedCardId ?? cardsStore.selectedCard?.id
  const trigger = lastTriggerElement
  lastTriggerElement = null
  lastSelectedCardId = null

  void nextTick(() => {
    if (cardsStore.detailsOpen) {
      return
    }

    if (trigger && trigger.isConnected) {
      trigger.focus()
      return
    }

    if (cardId !== undefined && typeof document !== 'undefined') {
      const fallback = document.querySelector<HTMLElement>(
        `[data-card-id="${cardId}"]`,
      )
      if (fallback?.isConnected) {
        fallback.focus()
        return
      }
    }

    // Deletion removes both the trigger and the card element. Return focus to
    // the board's stable Create Card action instead of leaving it on <body>.
    if (createCardButtonRef.value?.isConnected) {
      createCardButtonRef.value.focus()
    }
  })
}

function closeCardDetails() {
  cardsStore.closeCardDetails()
}

watch(detailsOpen, (open, wasOpen) => {
  if (wasOpen && !open) {
    restoreDetailsFocus()
  }
})

function onStartEdit() {
  cardsStore.startCardEdit()
}

function onCancelEdit() {
  cardsStore.cancelCardEdit()
}

function onSaveEdit(fields: CardEditFields) {
  void cardsStore.saveCardEdit(fields)
}

function onNextStage() {
  void cardsStore.advanceCard()
}

function onSaveAssignment(fields: AssignmentSaveInput) {
  void cardsStore.saveCardAssignment(fields)
}

function onAssignToMe() {
  void cardsStore.assignCardToMe()
}

function onRemoveAssignment() {
  void cardsStore.removeCardAssignment()
}

function onAddComment(text: string) {
  void cardsStore.createComment(text)
}

function onDeleteCard() {
  void cardsStore.deleteCard()
}

const describedBy = computed(() =>
  filterNotice.value ? myCardsDescriptionId : undefined,
)

onMounted(() => {
  void cardsStore.loadBoard()
})
</script>

<template>
  <section class="board-shell" aria-label="Cards board">
    <div class="board-controls">
      <label class="my-cards-toggle">
        <input
          type="checkbox"
          :checked="myCardsEnabled"
          :disabled="!canUseMyCards"
          :aria-describedby="describedBy"
          @change="onMyCardsChange"
        />
        My Cards
      </label>
      <p
        v-if="filterNotice"
        :id="myCardsDescriptionId"
        class="board-filter-status"
        role="status"
        aria-live="polite"
      >
        {{ filterNotice }}
      </p>
      <button
        ref="createCardButtonRef"
        type="button"
        class="modal-close-button modal-primary-button board-create-button"
        aria-haspopup="dialog"
        @click="openCreateCard"
      >Create Card</button>
    </div>
    <p
      v-if="createSuccessMessage"
      class="board-state board-create-success"
      role="status"
      aria-live="polite"
      dir="auto"
    >
      {{ createSuccessMessage }}
    </p>
    <p
      v-if="loadState === 'idle' || loadState === 'loading'"
      class="board-state"
      role="status"
    >
      Loading cards...
    </p>
    <p
      v-else-if="loadState === 'error'"
      class="board-state board-state-error"
      role="alert"
      dir="auto"
    >
      {{ errorMessage }}
    </p>
    <p
      v-else-if="!cardsStore.hasCards"
      class="board-state"
      role="status"
    >
      No cards yet.
    </p>
    <div v-else class="board">
      <BoardColumn
        v-for="group in groups"
        :key="group.column.status"
        :group="group"
        @select="onCardSelect"
      />
    </div>
    <CardCreateModal
      v-if="createOpen"
      :mutation-state="createMutationState"
      :mutation-error="createError"
      :error-field="createErrorField"
      :mutation-ambiguous="createAmbiguous"
      :ambiguity-acknowledged="createAmbiguityAcknowledged"
      @close="closeCreateCard"
      @submit="onCreateCard"
      @acknowledge-ambiguity="onAcknowledgeCreateAmbiguity"
    />
    <CardDetailsModal
      v-if="detailsOpen"
      :card="selectedCard"
      :details-load-state="cardDetailsLoadState"
      :details-error="cardDetailsError"
      :edit-open="editOpen"
      :mutation-state="cardMutationState"
      :mutation-error="cardMutationError"
      :comments="comments"
      :comments-load-state="commentsLoadState"
      :comments-error="commentsError"
      :comment-mutation-state="commentMutationState"
      :comment-mutation-error="commentMutationError"
      :comment-mutation-ambiguous="commentAmbiguous"
      :comment-ambiguity-acknowledged="commentAmbiguityAcknowledged"
      :viewer-id="effectiveUserId"
      :viewer-role="effectiveRole"
      @close="closeCardDetails"
      @start-edit="onStartEdit"
      @cancel-edit="onCancelEdit"
      @save-edit="onSaveEdit"
      @next-stage="onNextStage"
      @save-assignment="onSaveAssignment"
      @assign-to-me="onAssignToMe"
      @remove-assignment="onRemoveAssignment"
      @add-comment="onAddComment"
      @acknowledge-comment-ambiguity="onAcknowledgeCommentAmbiguity"
      @delete="onDeleteCard"
    />
  </section>
</template>
