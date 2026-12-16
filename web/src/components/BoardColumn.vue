<script setup lang="ts">
import type { BoardGroup } from '../board/board'
import BoardCard from './BoardCard.vue'

defineProps<{
  group: BoardGroup
}>()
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
      />
    </div>
  </section>
</template>
