<script setup lang="ts">
import type { Card } from '../board/board'

const props = defineProps<{
  card: Card
}>()

const emit = defineEmits<{
  select: [card: Card, trigger: HTMLElement | null]
}>()

function triggerFromEvent(event: Event): HTMLElement | null {
  return event.currentTarget instanceof HTMLElement
    ? event.currentTarget
    : null
}

function onSelect(event: Event) {
  emit('select', props.card, triggerFromEvent(event))
}

function onKeydown(event: KeyboardEvent) {
  if (
    event.key === 'Enter' ||
    event.key === ' ' ||
    event.key === 'Spacebar'
  ) {
    event.preventDefault()
    emit('select', props.card, triggerFromEvent(event))
  }
}
</script>

<template>
  <article
    class="card"
    :data-card-id="card.id"
    role="button"
    tabindex="0"
    aria-haspopup="dialog"
    :aria-label="`View details for ${card.title}`"
    @click="onSelect"
    @keydown="onKeydown"
  >
    <h3 dir="auto">{{ card.title }}</h3>
    <p dir="auto">{{ card.description }}</p>
  </article>
</template>
