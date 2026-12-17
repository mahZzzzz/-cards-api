<script setup lang="ts">
import type { BoardGroup, Card } from '../board/board'
import BoardCard from './BoardCard.vue'

defineProps<{
  group: BoardGroup
}>()

const emit = defineEmits<{
  select: [card: Card, trigger: HTMLElement | null]
}>()

function onSelect(card: Card, trigger: HTMLElement | null) {
  emit('select', card, trigger)
}
</script>

<template>
  <section
    class="column"
    :data-status="group.column.status"
    :aria-labelledby="`board-column-${group.column.status}`"
  >
    <h2 :id="`board-column-${group.column.status}`">
      {{ group.column.label }}
    </h2>
    <div class="card-list">
      <BoardCard
        v-for="card in group.cards"
        :key="card.id"
        :card="card"
        @select="onSelect"
      />
    </div>
  </section>
</template>
