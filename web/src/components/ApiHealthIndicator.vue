<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { apiClient } from '../api/instance'
import {
  apiHealthMessage,
  checkApiHealth,
  type ApiHealthState,
} from '../health/health'

const healthState = ref<ApiHealthState>('checking')

const statusText = computed(() => apiHealthMessage(healthState.value))
const statusClass = computed(() => ({
  'api-status-online': healthState.value === 'online',
  'api-status-offline': healthState.value === 'offline',
}))

onMounted(async () => {
  healthState.value = await checkApiHealth(apiClient)
})
</script>

<template>
  <p
    id="api-status"
    class="api-status"
    :class="statusClass"
    role="status"
    aria-live="polite"
  >
    {{ statusText }}
  </p>
</template>
