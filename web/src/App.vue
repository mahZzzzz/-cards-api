<script setup lang="ts">
import { storeToRefs } from 'pinia'
import BoardAssistant from './components/BoardAssistant.vue'
import CardsBoard from './components/CardsBoard.vue'
import PrdUploadPanel from './components/PrdUploadPanel.vue'
import { useAuthStore } from './stores/auth'

const authStore = useAuthStore()
const { isAuthenticated, identityLabel, sessionExpiredMessage } =
  storeToRefs(authStore)
</script>

<template>
  <main class="foundation-shell">
    <h1>Cards Board</h1>
    <p class="foundation-note">
      Vue 3 frontend preview. The vanilla frontend in
      <code>frontend/</code> remains the active application.
    </p>
    <p
      v-if="isAuthenticated"
      class="session-identity"
      data-testid="session-identity"
    >
      Signed in as {{ identityLabel }}
    </p>
    <p
      v-if="sessionExpiredMessage"
      class="session-expired-message board-state-error"
      role="alert"
    >
      {{ sessionExpiredMessage }}
    </p>
    <PrdUploadPanel />
    <BoardAssistant />
    <CardsBoard />
  </main>
</template>
