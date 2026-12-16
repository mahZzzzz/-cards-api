<script setup lang="ts">
import { computed, onMounted, watch } from 'vue'
import { storeToRefs } from 'pinia'
import BoardColumn from './BoardColumn.vue'
import { useCardsStore } from '../stores/cards'

const props = withDefaults(
  defineProps<{
    /**
     * Injectable identity dependency until the auth-migration batch. The host
     * supplies the verified positive integer user id; absent means unavailable.
     */
    currentUserId?: number | null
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
} = storeToRefs(cardsStore)

const myCardsDescriptionId = 'my-cards-status'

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

function onMyCardsChange(event: Event) {
  const input = event.target as HTMLInputElement
  void cardsStore.setMyCardsEnabled(input.checked).then(() => {
    input.checked = cardsStore.myCardsEnabled
  })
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
    </div>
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
      />
    </div>
  </section>
</template>
