<script setup lang="ts">
import BoardAssistant from './components/BoardAssistant.vue'
import CardsBoard from './components/CardsBoard.vue'
import PrdUploadPanel from './components/PrdUploadPanel.vue'
</script>

<template>
  <main class="foundation-shell">
    <h1>Cards Board</h1>
    <p class="foundation-note">
      Vue 3 frontend preview. The vanilla frontend in
      <code>frontend/</code> remains the active application.
    </p>
    <PrdUploadPanel />
    <BoardAssistant />
    <CardsBoard />
  </main>
</template>
