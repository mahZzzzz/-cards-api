<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { apiClient } from '../api/instance'
import { useAuthStore } from '../stores/auth'

const authStore = useAuthStore()
const { isSigningIn, loginError, sessionExpiredMessage } = storeToRefs(authStore)

const username = ref('')
const password = ref('')
const usernameInput = ref<HTMLInputElement | null>(null)
const errorMessageRef = ref<HTMLElement | null>(null)

const errorMessage = computed(
  () => loginError.value || sessionExpiredMessage.value,
)

watch(errorMessage, (message) => {
  if (message) {
    void nextTick(() => errorMessageRef.value?.focus())
  }
})

onMounted(() => {
  // A session-expiry (or retained login error) alert is already present on
  // mount: focus and announce it instead of the username input so the two
  // initial focus targets never conflict.
  if (errorMessage.value) {
    errorMessageRef.value?.focus()
  } else {
    usernameInput.value?.focus()
  }
})

async function onSubmit() {
  if (isSigningIn.value) {
    return
  }

  const signedIn = await authStore.signIn(
    { username: username.value, password: password.value },
    apiClient,
  )

  if (signedIn) {
    password.value = ''
  }
}
</script>

<template>
  <section class="login-screen" aria-labelledby="login-heading">
    <div class="login-panel">
      <h1 id="login-heading">Cards Board</h1>
      <p>Sign in to manage your project cards.</p>
      <form
        id="login-form"
        class="login-form"
        :aria-busy="isSigningIn"
        :aria-describedby="errorMessage ? 'login-error' : undefined"
        @submit.prevent="onSubmit"
      >
        <label for="login-username">Username</label>
        <input
          id="login-username"
          ref="usernameInput"
          v-model="username"
          type="text"
          name="username"
          autocomplete="username"
          required
          :disabled="isSigningIn"
        />
        <label for="login-password">Password</label>
        <input
          id="login-password"
          v-model="password"
          type="password"
          name="password"
          autocomplete="current-password"
          required
          :disabled="isSigningIn"
        />
        <button
          id="login-submit-btn"
          type="submit"
          class="modal-primary-button login-submit-button"
          :disabled="isSigningIn"
        >
          {{ isSigningIn ? 'Signing in...' : 'Sign In' }}
        </button>
      </form>
      <p class="visually-hidden" role="status" aria-live="polite">
        {{ isSigningIn ? 'Signing in...' : '' }}
      </p>
      <p
        v-if="errorMessage"
        id="login-error"
        ref="errorMessageRef"
        class="login-error board-state-error"
        role="alert"
        aria-live="assertive"
        tabindex="-1"
        dir="auto"
      >
        {{ errorMessage }}
      </p>
    </div>
  </section>
</template>
