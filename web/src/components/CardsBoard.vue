<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import BoardColumn from './BoardColumn.vue'
import CardCreateModal from './CardCreateModal.vue'
import CardDetailsModal from './CardDetailsModal.vue'
import { useCardsStore } from '../stores/cards'
import type { Card } from '../board/board'
import type { CardCreateFields } from '../board/cardCreate'
import type {
  AssignmentSaveInput,
  CardEditFields,
  UserRole,
} from '../board/cardDetails'

const props = withDefaults(
  defineProps<{
    /**
     * Injectable identity dependency until the auth-migration batch. The host
     * supplies the verified positive integer user id; absent means unavailable.
     */
    currentUserId?: number | null
    /** Injectable role dependency until the auth-migration batch. */
    currentRole?: UserRole | null
  }>(),
  {
    currentUserId: null,
  },
)

const cardsStore = useCardsStore()
const {
  groups,
  loadState,
  errorMessage,
  myCardsEnabled,
  canUseMyCards,
  filterNotice,
  currentRole,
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
  createSuccessMessage,
  comments,
  commentsLoadState,
  commentsError,
  commentMutationState,
  commentMutationError,
} = storeToRefs(cardsStore)

const myCardsDescriptionId = 'my-cards-status'
const createCardButtonRef = ref<HTMLButtonElement | null>(null)
let lastTriggerElement: HTMLElement | null = null

watch(createOpen, (open, wasOpen) => {
  if (wasOpen && !open) {
    void nextTick(() => createCardButtonRef.value?.focus())
  }
})

watch(
  () => props.currentUserId,
  (userId) => {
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
  () => props.currentRole,
  (role) => {
    if (role !== undefined) {
      cardsStore.setCurrentRole(role)
    }
  },
  { immediate: true },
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

function onMyCardsChange(event: Event) {
  const input = event.target as HTMLInputElement
  void cardsStore.setMyCardsEnabled(input.checked).then(() => {
    input.checked = cardsStore.myCardsEnabled
  })
}

function onCardSelect(card: Card, trigger: HTMLElement | null) {
  lastTriggerElement =
    trigger ??
    (typeof document !== 'undefined' &&
    document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null)
  void cardsStore.openCardDetails(card)
}

function closeCardDetails() {
  const cardId = cardsStore.selectedCard?.id
  cardsStore.closeCardDetails()
  const trigger = lastTriggerElement
  lastTriggerElement = null

  void nextTick(() => {
    if (trigger && trigger.isConnected) {
      trigger.focus()
      return
    }

    if (cardId !== undefined && typeof document !== 'undefined') {
      const fallback = document.querySelector<HTMLElement>(
        `[data-card-id="${cardId}"]`,
      )
      fallback?.focus()
    }
  })
}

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
      @close="closeCreateCard"
      @submit="onCreateCard"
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
      :viewer-id="props.currentUserId"
      :viewer-role="currentRole"
      @close="closeCardDetails"
      @start-edit="onStartEdit"
      @cancel-edit="onCancelEdit"
      @save-edit="onSaveEdit"
      @next-stage="onNextStage"
      @save-assignment="onSaveAssignment"
      @assign-to-me="onAssignToMe"
      @remove-assignment="onRemoveAssignment"
      @add-comment="onAddComment"
      @delete="onDeleteCard"
    />
  </section>
</template>
