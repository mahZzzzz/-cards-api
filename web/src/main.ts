import { createApp } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import App from './App.vue'
import './style.css'
import { apiClient } from './api/instance'
import { useAuthStore } from './stores/auth'

async function bootstrap() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const app = createApp(App).use(pinia)
  const authStore = useAuthStore(pinia)

  authStore.restoreSession()
  await authStore.hydrateIdentity(apiClient)

  app.mount('#app')
}

void bootstrap()
