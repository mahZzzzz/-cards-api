<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { usePrdPreviewStore } from '../stores/prd'
import { prdAddConfirmationMessage } from '../prd/prdPreview'

const prdStore = usePrdPreviewStore()
const {
  previewState,
  previewError,
  previewMessage,
  drafts,
  selectedDraftIds,
  ambiguities,
  createState,
  createError,
  createMessage,
  createAmbiguous,
  createAmbiguityAcknowledged,
  allDraftsSelected,
} = storeToRefs(prdStore)

const fileInputRef = ref<HTMLInputElement | null>(null)
const resultsHeadingRef = ref<HTMLElement | null>(null)
const statusRef = ref<HTMLElement | null>(null)
const useOcr = ref(false)

const isUploading = computed(() => previewState.value === 'uploading')
const isSaving = computed(() => createState.value === 'saving')
const needsAmbiguityAcknowledgement = computed(
  () => createAmbiguous.value && !createAmbiguityAcknowledged.value,
)
const isBusy = computed(() => isUploading.value || isSaving.value)
const hasDrafts = computed(() => drafts.value.length > 0)
const hasError = computed(() =>
  Boolean(previewError.value || createError.value),
)

const statusText = computed(() => {
  if (isUploading.value) {
    return 'Analyzing PDF and generating cards...'
  }

  if (previewError.value) {
    return previewError.value
  }

  if (createError.value) {
    return createError.value
  }

  if (createMessage.value) {
    return createMessage.value
  }

  return previewMessage.value
})

const showEmptyState = computed(
  () =>
    previewState.value === 'ready' &&
    !hasDrafts.value &&
    !createMessage.value &&
    !createError.value,
)

watch(previewState, (state) => {
  if (state === 'ready' && hasDrafts.value) {
    void nextTick(() => resultsHeadingRef.value?.focus())
  }
})

watch(hasError, (value) => {
  if (value) {
    void nextTick(() => statusRef.value?.focus())
  }
})

watch(createMessage, (message) => {
  if (message) {
    void nextTick(() => statusRef.value?.focus())
  }
})

function submitUpload() {
  if (isBusy.value) {
    return
  }

  const file = fileInputRef.value?.files?.[0] ?? null
  void prdStore.loadPreview(file, useOcr.value)
}

function toggleSelection(draftId: number) {
  prdStore.toggleDraftSelection(draftId)
}

function toggleAll() {
  prdStore.toggleAllDraftsSelection()
}

function acknowledgeAmbiguity(event: Event) {
  prdStore.acknowledgeCreateAmbiguity(
    (event.target as HTMLInputElement).checked,
  )
}

function addSelected() {
  if (isSaving.value || needsAmbiguityAcknowledgement.value) {
    return
  }

  if (prdStore.selectedCount === 0) {
    prdStore.reportNoSelection()
    return
  }

  // Preserve the legacy confirmation before the sequential POST /cards loop.
  if (
    typeof window !== 'undefined' &&
    typeof window.confirm === 'function' &&
    !window.confirm(prdAddConfirmationMessage(prdStore.selectedCount))
  ) {
    return
  }

  void prdStore.createSelectedDrafts()
}
</script>

<template>
  <section
    id="prd-upload-section"
    class="prd-upload-section"
    aria-labelledby="prd-upload-title"
    :aria-busy="isBusy ? 'true' : undefined"
  >
    <h2 id="prd-upload-title">Generate Cards with AI</h2>

    <p>Upload a Persian or English PDF to generate suggested project cards.</p>

    <form id="prd-upload-form" @submit.prevent="submitUpload">
      <label for="prd-file">Select your PRD (PDF)</label>

      <input
        id="prd-file"
        ref="fileInputRef"
        type="file"
        accept=".pdf,application/pdf"
        required
        :disabled="isBusy"
      />

      <label class="prd-ocr-label" for="prd-use-ocr">
        <input
          id="prd-use-ocr"
          v-model="useOcr"
          type="checkbox"
          :disabled="isBusy"
        />
        Use OCR for Persian or scanned PDFs
      </label>

      <button
        id="prd-generate-btn"
        type="submit"
        class="modal-close-button"
        :disabled="isBusy"
      >
        {{ isUploading ? 'Generating...' : 'Generate Draft Cards' }}
      </button>
    </form>

    <p
      id="prd-upload-status"
      ref="statusRef"
      class="prd-upload-status"
      :class="{ 'board-state-error': hasError }"
      :role="hasError ? 'alert' : 'status'"
      :aria-live="hasError ? undefined : 'polite'"
      :tabindex="hasError || createMessage ? -1 : undefined"
      dir="auto"
    >
      {{ statusText }}
    </p>

    <div v-if="hasDrafts" id="prd-results" class="prd-results">
      <h3 id="prd-results-title" ref="resultsHeadingRef" tabindex="-1">
        Suggested Cards
      </h3>

      <p>Review the suggested cards before adding them to your board.</p>

      <ul id="prd-draft-list" class="prd-draft-list">
        <li
          v-for="draft in drafts"
          :key="draft.id"
          class="prd-draft-card"
        >
          <article :aria-labelledby="`prd-draft-title-${draft.id}`">
            <label
              class="prd-card-select"
              :for="`prd-draft-select-${draft.id}`"
            >
              <input
                :id="`prd-draft-select-${draft.id}`"
                class="prd-card-checkbox"
                type="checkbox"
                :checked="selectedDraftIds.includes(draft.id)"
                :disabled="isSaving"
                @change="toggleSelection(draft.id)"
              />
              Select this card<span class="visually-hidden" dir="auto">: {{ draft.title }}</span>
            </label>

            <h4 :id="`prd-draft-title-${draft.id}`" dir="auto">
              {{ draft.title }}
            </h4>

            <p dir="auto">{{ draft.goal }}</p>

            <small dir="auto">Source: {{ draft.prdSection }}</small>

            <!-- Advisory only: never changes the checkbox or creation flow. -->
            <aside
              v-if="draft.duplicateNotice"
              class="prd-duplicate-notice"
              role="note"
            >
              <strong class="prd-duplicate-heading" dir="auto">
                {{ draft.duplicateNotice.message }}
              </strong>

              <ul class="prd-duplicate-matches">
                <li
                  v-for="(match, matchIndex) in draft.duplicateNotice.matches"
                  :key="matchIndex"
                  dir="auto"
                >
                  <span class="prd-duplicate-title" dir="auto">
                    {{ match.title }}
                  </span>
                  <span
                    v-if="match.score !== null"
                    class="prd-duplicate-score"
                  >
                    — similarity {{ match.score }}
                  </span>
                </li>
              </ul>
            </aside>
          </article>
        </li>
      </ul>

      <label
        v-if="createAmbiguous"
        class="ambiguous-ack"
        for="prd-ambiguous-ack"
      >
        <input
          id="prd-ambiguous-ack"
          type="checkbox"
          :checked="createAmbiguityAcknowledged"
          :disabled="isSaving"
          @change="acknowledgeAmbiguity"
        />
        I understand a selected card may already have been added and want to try again
      </label>

      <div class="prd-review-actions">
        <button
          id="prd-select-all-btn"
          type="button"
          class="modal-close-button"
          :disabled="isSaving"
          @click="toggleAll"
        >
          {{ allDraftsSelected ? 'Deselect All' : 'Select All' }}
        </button>

        <button
          id="prd-add-selected-btn"
          type="button"
          class="modal-close-button"
          :disabled="isSaving || needsAmbiguityAcknowledgement"
          @click="addSelected"
        >
          {{ isSaving ? 'Adding cards...' : 'Add Selected Cards to Board' }}
        </button>
      </div>

      <template v-if="ambiguities.length > 0">
        <h3>Questions and Ambiguities</h3>

        <ul id="prd-ambiguities">
          <li
            v-for="(ambiguity, ambiguityIndex) in ambiguities"
            :key="ambiguityIndex"
            dir="auto"
          >
            {{ ambiguity }}
          </li>
        </ul>
      </template>
    </div>

    <p v-else-if="showEmptyState" class="prd-empty-state" role="status">
      No draft cards are available.
    </p>
  </section>
</template>
