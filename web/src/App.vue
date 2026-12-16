<script setup lang="ts">
import { storeToRefs } from 'pinia'
import { useAppStore } from './stores/app'

const appStore = useAppStore()
const { apiBaseUrl } = storeToRefs(appStore)
</script>

<template>
  <main class="foundation-shell">
    <h1>Cards Board — Vue 3 workspace</h1>
    <p>
      B2.0 foundation only. The vanilla frontend in
      <code>frontend/</code> remains the active application.
    </p>
    <p>
      Typed API base:
      <code>{{ apiBaseUrl || '(development proxy)' }}</code>
    </p>
  </main>
</template>
