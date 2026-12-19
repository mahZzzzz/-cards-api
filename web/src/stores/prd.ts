import { defineStore, type Pinia } from 'pinia'
import {
  ApiError,
  isAmbiguousTransportFailure,
  type ApiClient,
} from '../api/client'
import { createCard as postCard } from '../api/cards'
import { previewPrd } from '../api/prd'
import { apiClient } from '../api/instance'
import { sanitizeBoardError } from '../board/board'
import {
  mapPrdPreview,
  planPrdDraftCreate,
  prdAmbiguousCreateMessage,
  prdCreateStatus,
  prdPreviewStatus,
  PRD_FILE_REQUIRED_MESSAGE,
  PRD_SELECTION_REQUIRED_MESSAGE,
  type PrdDraft,
} from '../prd/prdPreview'
import { useCardsStore } from './cards'
import { bindAuthSessionReset, useAuthStore } from './auth'

export type PrdPreviewState = 'idle' | 'uploading' | 'ready' | 'error'
export type PrdCreateState = 'idle' | 'saving'

export const PRD_PREVIEW_ERROR_MESSAGE = 'Could not generate draft cards.'

/**
 * Mutation-style sanitization: client-error details are shown as plain text,
 * while server failures and transport exceptions stay behind the static
 * fallback so stack traces or secrets are never rendered.
 */
function sanitizePrdError(error: unknown, fallback: string): string {
  if (!(error instanceof ApiError) || error.status >= 500) {
    return fallback
  }

  return sanitizeBoardError(error.detail, fallback)
}

const usePrdPreviewStoreDefinition = defineStore('prdPreview', {
  state: () => ({
    previewState: 'idle' as PrdPreviewState,
    previewError: '',
    previewMessage: '',
    drafts: [] as PrdDraft[],
    selectedDraftIds: [] as number[],
    ambiguities: [] as string[],
    createState: 'idle' as PrdCreateState,
    createError: '',
    createMessage: '',
    createAmbiguous: false,
    createAmbiguityAcknowledged: false,
    previewRequestId: 0,
  }),
  getters: {
    /**
     * Selected drafts always follow preview order, matching the legacy DOM
     * checkbox order used for the sequential POST /cards calls.
     */
    selectedDrafts: (state): PrdDraft[] =>
      state.drafts.filter((draft) =>
        state.selectedDraftIds.includes(draft.id),
      ),
    selectedCount: (state): number => state.selectedDraftIds.length,
    allDraftsSelected: (state): boolean =>
      state.drafts.length > 0 &&
      state.drafts.every((draft) =>
        state.selectedDraftIds.includes(draft.id),
      ),
  },
  actions: {
    resetSessionState(): void {
      this.previewRequestId += 1
      this.previewState = 'idle'
      this.previewError = ''
      this.previewMessage = ''
      this.drafts = []
      this.selectedDraftIds = []
      this.ambiguities = []
      this.createState = 'idle'
      this.createError = ''
      this.createMessage = ''
      this.createAmbiguous = false
      this.createAmbiguityAcknowledged = false
    },
    acknowledgeCreateAmbiguity(acknowledged = true): void {
      if (this.createAmbiguous) {
        this.createAmbiguityAcknowledged = acknowledged
      }
    },
    reportMissingFile(): void {
      this.previewState = 'error'
      this.previewError = PRD_FILE_REQUIRED_MESSAGE
      this.previewMessage = ''
    },
    /**
     * Upload the PDF through the typed multipart wrapper and replace the
     * preview with the generated drafts. A new preview starts unselected,
     * exactly like the legacy checkboxes. Duplicate matches are advisory and
     * never filter drafts or alter selection.
     */
    async loadPreview(
      file: File | null | undefined,
      useOcr: boolean,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      if (this.previewState === 'uploading') {
        return false
      }

      if (!file) {
        this.reportMissingFile()
        return false
      }

      const authStore = useAuthStore()
      const sessionEpoch = authStore.sessionEpoch
      const requestId = this.previewRequestId + 1
      this.previewRequestId = requestId
      this.previewState = 'uploading'
      this.previewError = ''
      this.previewMessage = ''
      this.drafts = []
      this.selectedDraftIds = []
      this.ambiguities = []
      this.createError = ''
      this.createMessage = ''
      this.createAmbiguous = false
      this.createAmbiguityAcknowledged = false

      try {
        const breakdown = await previewPrd(client, file, { use_ocr: useOcr })

        if (
          this.previewRequestId !== requestId ||
          authStore.sessionEpoch !== sessionEpoch
        ) {
          return false
        }

        const model = mapPrdPreview(breakdown)
        this.drafts = [...model.drafts]
        this.ambiguities = [...model.ambiguities]
        this.previewState = 'ready'
        this.previewMessage = prdPreviewStatus(model.drafts.length)
        return true
      } catch (error) {
        if (
          this.previewRequestId !== requestId ||
          authStore.sessionEpoch !== sessionEpoch
        ) {
          return false
        }

        this.previewState = 'error'
        this.previewError = sanitizePrdError(error, PRD_PREVIEW_ERROR_MESSAGE)
        this.previewMessage = ''
        return false
      }
    },
    toggleDraftSelection(draftId: number): void {
      if (!this.drafts.some((draft) => draft.id === draftId)) {
        return
      }

      this.selectedDraftIds = this.selectedDraftIds.includes(draftId)
        ? this.selectedDraftIds.filter((id) => id !== draftId)
        : [...this.selectedDraftIds, draftId]
    },
    toggleAllDraftsSelection(): void {
      if (this.drafts.length === 0) {
        this.selectedDraftIds = []
        return
      }

      this.selectedDraftIds = this.allDraftsSelected
        ? []
        : this.drafts.map((draft) => draft.id)
    },
    reportNoSelection(): void {
      this.createError = PRD_SELECTION_REQUIRED_MESSAGE
      this.createMessage = ''
    },
    /**
     * Create the selected drafts sequentially through POST /cards, then
     * refresh the board once with the active All Cards/My Cards filter. This
     * mirrors the legacy loop: successful drafts disappear, failures stay
     * selected for retry, a 401 stops further attempts, and the summary keeps
     * the added/failed counts. The saving guard prevents duplicate submissions.
     */
    async createSelectedDrafts(
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      if (this.createState === 'saving') {
        return false
      }

      if (this.createAmbiguous && !this.createAmbiguityAcknowledged) {
        return false
      }

      const selected = [...this.selectedDrafts]

      if (selected.length === 0) {
        this.reportNoSelection()
        return false
      }

      const authStore = useAuthStore()
      const sessionEpoch = authStore.sessionEpoch
      this.createState = 'saving'
      this.createAmbiguous = false
      this.createAmbiguityAcknowledged = false
      this.createError = ''
      this.createMessage = ''

      let addedCount = 0
      let failedCount = 0
      let ambiguous = false

      for (const draft of selected) {
        if (authStore.sessionEpoch !== sessionEpoch) {
          return false
        }

        try {
          await postCard(client, planPrdDraftCreate(draft))

          if (authStore.sessionEpoch !== sessionEpoch) {
            return false
          }

          addedCount += 1
          this.drafts = this.drafts.filter((item) => item.id !== draft.id)
          this.selectedDraftIds = this.selectedDraftIds.filter(
            (id) => id !== draft.id,
          )
        } catch (error) {
          if (authStore.sessionEpoch !== sessionEpoch) {
            return false
          }

          if (isAmbiguousTransportFailure(error)) {
            ambiguous = true
            this.createAmbiguous = true
            this.createAmbiguityAcknowledged = false
            this.createError = prdAmbiguousCreateMessage(addedCount)
            break
          }

          failedCount += 1

          if (error instanceof ApiError && error.status === 401) {
            break
          }
        }
      }

      // Reuse the cards store plan so My Cards stays active after creation.
      await useCardsStore().loadBoard(client)

      if (authStore.sessionEpoch !== sessionEpoch) {
        return false
      }

      this.createState = 'idle'
      if (!ambiguous) {
        this.createMessage = prdCreateStatus(addedCount, failedCount)
      }
      return addedCount > 0
    },
  },
})

export function usePrdPreviewStore(pinia?: Pinia) {
  const store = usePrdPreviewStoreDefinition(pinia)
  bindAuthSessionReset(store, pinia)
  return store
}
