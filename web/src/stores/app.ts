import { defineStore } from 'pinia'
import { apiBaseUrl } from '../config/api'

export const useAppStore = defineStore('app', {
  state: () => ({
    apiBaseUrl,
  }),
})
