<script setup lang="ts">
import { storeToRefs } from 'pinia'
import { apiClient } from './api/instance'
import ApiHealthIndicator from './components/ApiHealthIndicator.vue'
import BoardAssistant from './components/BoardAssistant.vue'
import CardsBoard from './components/CardsBoard.vue'
import LoginForm from './components/LoginForm.vue'
import PrdUploadPanel from './components/PrdUploadPanel.vue'
import { useAuthStore } from './stores/auth'

const authStore = useAuthStore()
const { isAuthenticated, identityLabel, isSigningOut } =
  storeToRefs(authStore)

function onLogout() {
  void authStore.signOut(apiClient)
}
</script>

<template>
  <main class="foundation-shell">
    <LoginForm v-if="!isAuthenticated" />
    <template v-else>
      <header class="app-header">
        <h1>Cards Board</h1>
        <ApiHealthIndicator />
        <p class="foundation-note">
          Vue 3 frontend preview. The vanilla frontend in
          <code>frontend/</code> remains the active application.
        </p>
        <div class="session-bar">
          <p class="session-identity" data-testid="session-identity">
            Signed in as {{ identityLabel }}
          </p>
          <button
            id="logout-btn"
            type="button"
            class="secondary logout-button"
            :disabled="isSigningOut"
            @click="onLogout"
          >
            {{ isSigningOut ? 'Logging out...' : 'Log out' }}
          </button>
        </div>
      </header>
      <PrdUploadPanel />
      <BoardAssistant />
      <CardsBoard />
    </template>
  </main>
</template>
