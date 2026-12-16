<script setup lang="ts">
import { onMounted } from 'vue'
import { storeToRefs } from 'pinia'
import BoardColumn from './BoardColumn.vue'
import { useCardsStore } from '../stores/cards'

const cardsStore = useCardsStore()
const { groups, loadState, errorMessage } = storeToRefs(cardsStore)

onMounted(() => {
  void cardsStore.loadBoard()
})
</script>

<template>
  <section class="board-shell" aria-label="Cards board">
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
