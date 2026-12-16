<script setup lang="ts">
import type { Card } from '../board/board'

defineProps<{
  card: Card
}>()
</script>

<template>
  <article class="card" :data-card-id="card.id">
    <h3 dir="auto">{{ card.title }}</h3>
    <p dir="auto">{{ card.description }}</p>
  </article>
</template>
