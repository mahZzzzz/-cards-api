<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  planCardCreate,
  type CardCreateField,
  type CardCreateFields,
} from '../board/cardCreate'
import {
  CARD_DESCRIPTION_MAX_LENGTH,
  CARD_TITLE_MAX_LENGTH,
  getFocusableElements,
  isBackdropClick,
  isEscapeKey,
  nextFocusIndex,
} from '../board/cardDetails'
import type { CardMutationState } from '../stores/cards'

const props = withDefaults(
  defineProps<{
    mutationState?: CardMutationState
    mutationError?: string
    errorField?: CardCreateField | null
    mutationAmbiguous?: boolean
    ambiguityAcknowledged?: boolean
  }>(),
  {
    mutationState: 'idle',
    mutationError: '',
    errorField: null,
    mutationAmbiguous: false,
    ambiguityAcknowledged: false,
  },
)

const emit = defineEmits<{
  close: []
  submit: [fields: CardCreateFields]
  acknowledgeAmbiguity: [acknowledged: boolean]
}>()

const dialogRef = ref<HTMLElement | null>(null)
const titleInputRef = ref<HTMLInputElement | null>(null)
const descriptionInputRef = ref<HTMLTextAreaElement | null>(null)
const errorRef = ref<HTMLElement | null>(null)
const title = ref('')
const description = ref('')

const isSaving = computed(() => props.mutationState === 'saving')
const needsAmbiguityAcknowledgement = computed(
  () => props.mutationAmbiguous && !props.ambiguityAcknowledged,
)

// Disabling the focused submit control drops focus to <body>. Keep focus
// inside the open dialog while saving so the focus trap remains active.
watch(isSaving, (saving, wasSaving) => {
  if (saving && !wasSaving) {
    void nextTick(() => dialogRef.value?.focus())
  }
})

function focusField(field: CardCreateField) {
  const target =
    field === 'title' ? titleInputRef.value : descriptionInputRef.value
  target?.focus()
}

watch(
  [() => props.mutationError, () => props.errorField],
  ([message, field]) => {
    if (message && !field) {
      void nextTick(() => errorRef.value?.focus())
    }
  },
)

function submitCreate() {
  if (isSaving.value || needsAmbiguityAcknowledgement.value) {
    return
  }

  const plan = planCardCreate({
    title: title.value,
    description: description.value,
  })

  if (!plan.ok) {
    void nextTick(() => focusField(plan.field))
  }

  emit('submit', {
    title: title.value,
    description: description.value,
  })
}

function acknowledgeAmbiguity(event: Event) {
  emit('acknowledgeAmbiguity', (event.target as HTMLInputElement).checked)
}

function requestClose() {
  if (isSaving.value) {
    return
  }

  emit('close')
}

function onBackdropClick(event: MouseEvent) {
  if (!isBackdropClick(event.target, event.currentTarget)) {
    return
  }

  if (isSaving.value) {
    // Clicking the non-focusable backdrop blurs the dialog even when the close
    // request is refused; restore focus so the modal trap stays active.
    dialogRef.value?.focus()
    return
  }

  requestClose()
}

function onDocumentKeydown(event: KeyboardEvent) {
  if (isEscapeKey(event.key)) {
    if (isSaving.value) {
      return
    }

    event.preventDefault()
    requestClose()
    return
  }

  if (event.key !== 'Tab') {
    return
  }

  const dialog = dialogRef.value
  if (!dialog) {
    return
  }

  const focusable = getFocusableElements(dialog)
  if (focusable.length === 0) {
    event.preventDefault()
    dialog.focus()
    return
  }

  const activeElement = document.activeElement
  const currentIndex =
    activeElement instanceof HTMLElement
      ? focusable.indexOf(activeElement)
      : -1
  const nextIndex = nextFocusIndex(
    focusable.length,
    currentIndex,
    event.shiftKey,
  )

  event.preventDefault()
  focusable[nextIndex]?.focus()
}

onMounted(() => {
  document.addEventListener('keydown', onDocumentKeydown)
  void nextTick(() => {
    if (titleInputRef.value) {
      titleInputRef.value.focus()
    } else {
      dialogRef.value?.focus()
    }
  })
})

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onDocumentKeydown)
})
</script>

<template>
  <div class="modal-backdrop" @click="onBackdropClick">
    <div
      ref="dialogRef"
      class="modal-content card-create-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="create-card-modal-title"
      :aria-busy="isSaving ? 'true' : undefined"
      tabindex="-1"
    >
      <h2 id="create-card-modal-title">Create New Card</h2>

      <form
        class="card-edit-form card-create-form"
        @submit.prevent="submitCreate"
      >
        <label for="create-card-title">Title</label>
        <input
          id="create-card-title"
          ref="titleInputRef"
          v-model="title"
          type="text"
          dir="auto"
          :maxlength="CARD_TITLE_MAX_LENGTH"
          placeholder="Enter card title"
          required
          autofocus
          :disabled="isSaving"
          :aria-invalid="errorField === 'title' ? 'true' : undefined"
          :aria-describedby="
            mutationError && (errorField === 'title' || !errorField)
              ? 'create-card-error'
              : undefined
          "
        />

        <label for="create-card-description">Description</label>
        <textarea
          id="create-card-description"
          ref="descriptionInputRef"
          v-model="description"
          dir="auto"
          rows="4"
          :maxlength="CARD_DESCRIPTION_MAX_LENGTH"
          placeholder="Enter card description"
          :disabled="isSaving"
          :aria-invalid="errorField === 'description' ? 'true' : undefined"
          :aria-describedby="
            mutationError && (errorField === 'description' || !errorField)
              ? 'create-card-error'
              : undefined
          "
        ></textarea>

        <p
          v-if="mutationError"
          id="create-card-error"
          ref="errorRef"
          class="modal-state board-state-error card-mutation-error"
          role="alert"
          tabindex="-1"
          dir="auto"
        >
          {{ mutationError }}
        </p>

        <label
          v-if="mutationAmbiguous"
          class="ambiguous-ack"
          for="create-card-ambiguous-ack"
        >
          <input
            id="create-card-ambiguous-ack"
            type="checkbox"
            :checked="ambiguityAcknowledged"
            :disabled="isSaving"
            @change="acknowledgeAmbiguity"
          />
          I understand the card may already exist and want to try again
        </label>

        <div class="modal-actions">
          <button
            type="button"
            class="modal-close-button"
            :disabled="isSaving"
            @click="requestClose"
          >Cancel</button>
          <button
            type="submit"
            class="modal-close-button modal-primary-button"
            :disabled="isSaving || needsAmbiguityAcknowledgement"
          >{{ isSaving ? 'Creating...' : 'Create Card' }}</button>
        </div>
      </form>
    </div>
  </div>
</template>
