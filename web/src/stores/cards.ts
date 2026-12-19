import { defineStore, type Pinia } from 'pinia'
import {
  ApiError,
  isAmbiguousTransportFailure,
  type ApiClient,
} from '../api/client'
import {
  createCard as postCard,
  createComment as postComment,
  deleteCard as removeCard,
  getCard,
  listCards,
  listComments,
  updateCard as patchCard,
  type UpdateCardRequest,
} from '../api/cards'
import { apiClient } from '../api/instance'
import {
  groupCardsByStatus,
  MY_CARDS_UNAVAILABLE_MESSAGE,
  myCardsStatusMessage,
  normalizeUserId,
  planCardsRequest,
  sanitizeBoardError,
  type Card,
  type Comment,
} from '../board/board'
import {
  planCardCreate,
  type CardCreateField,
  type CardCreateFields,
} from '../board/cardCreate'
import {
  assignmentClearPlan,
  assignmentSavePlan,
  assignToMePlan,
  canDeleteCards,
  nextStageAction,
  normalizeRole,
  planCardEdit,
  planCommentCreate,
  type AssignmentSaveInput,
  type CardEditFields,
  type UserRole,
} from '../board/cardDetails'
import { bindAuthSessionReset, useAuthStore } from './auth'

export type BoardLoadState = 'idle' | 'loading' | 'ready' | 'error'
export type CardDetailsLoadState = BoardLoadState
export type CardMutationState = 'idle' | 'saving'

export const BOARD_LOAD_ERROR_MESSAGE = 'Could not load the cards board.'
export const CARD_DETAILS_LOAD_ERROR_MESSAGE = 'Could not load card details.'
export const COMMENTS_LOAD_ERROR_MESSAGE = 'Could not load comments.'
export const CARD_SAVE_ERROR_MESSAGE = 'Could not save changes.'
export const NEXT_STAGE_ERROR_MESSAGE =
  'Could not move the card to the next stage.'
export const TERMINAL_STAGE_MESSAGE =
  'This card cannot move to another stage.'
export const BLOCKED_STAGE_MESSAGE =
  'You cannot move this card to the next stage.'
export const ASSIGNMENT_SAVE_ERROR_MESSAGE = 'The assignment was not saved.'
export const COMMENT_CREATE_ERROR_MESSAGE = 'Could not add the comment.'
export const COMMENT_CREATE_AMBIGUOUS_MESSAGE =
  'The connection was lost after the request was sent. The comment may already have been added. Check the comments before trying again.'
export const CARD_CREATE_ERROR_MESSAGE = 'Could not create the card.'
export const CARD_CREATE_AMBIGUOUS_MESSAGE =
  'The connection was lost after the request was sent. The card may already have been created. Check the board before trying again.'
export const CARD_CREATED_MESSAGE = 'Card created.'
export const DELETE_CARD_ERROR_MESSAGE = 'Could not delete the card.'
export const DELETE_CARD_FORBIDDEN_MESSAGE =
  'You do not have permission to delete cards.'

function isAssignmentSaveInput(value: unknown): value is AssignmentSaveInput {
  return (
    typeof value === 'object' &&
    value !== null &&
    ('text' in value ||
      'accountIdRaw' in value ||
      'originalText' in value ||
      'originalAccountId' in value)
  )
}

function sanitizeRequestError(error: unknown, fallback: string): string {
  return error instanceof ApiError
    ? sanitizeBoardError(error.detail, fallback)
    : fallback
}

/**
 * Mutation errors expose only sanitized API validation/permission details for
 * client errors; server failures and transport exceptions stay behind the
 * static fallback so raw stack traces or secrets are never rendered.
 */
function sanitizeMutationError(error: unknown, fallback: string): string {
  if (!(error instanceof ApiError) || error.status >= 500) {
    return fallback
  }

  return sanitizeBoardError(error.detail, fallback)
}

const useCardsStoreDefinition = defineStore('cards', {
  state: () => ({
    cards: [] as Card[],
    loadState: 'idle' as BoardLoadState,
    errorMessage: '',
    boardRequestId: 0,
    myCardsEnabled: false,
    currentUserId: null as number | null,
    currentRole: null as UserRole | null,
    selectedCard: null as Card | null,
    detailsOpen: false,
    editOpen: false,
    cardDetailsLoadState: 'idle' as CardDetailsLoadState,
    cardDetailsError: '',
    cardMutationState: 'idle' as CardMutationState,
    cardMutationError: '',
    mutationRequestId: 0,
    createOpen: false,
    createMutationState: 'idle' as CardMutationState,
    createError: '',
    createErrorField: null as CardCreateField | null,
    createAmbiguous: false,
    createAmbiguityAcknowledged: false,
    createSuccessMessage: '',
    createRequestId: 0,
    comments: [] as Comment[],
    commentsLoadState: 'idle' as CardDetailsLoadState,
    commentsError: '',
    commentMutationState: 'idle' as CardMutationState,
    commentMutationError: '',
    commentAmbiguous: false,
    commentAmbiguityAcknowledged: false,
    commentRequestId: 0,
    detailsRequestId: 0,
  }),
  getters: {
    groups: (state) => groupCardsByStatus(state.cards),
    hasCards: (state) => state.cards.length > 0,
    canUseMyCards: (state) => normalizeUserId(state.currentUserId) !== null,
    filterNotice: (state): string => {
      if (normalizeUserId(state.currentUserId) === null) {
        return MY_CARDS_UNAVAILABLE_MESSAGE
      }

      if (!state.myCardsEnabled || state.loadState !== 'ready') {
        return ''
      }

      return myCardsStatusMessage(state.currentUserId as number, state.cards.length)
    },
  },
  actions: {
    /**
     * Drop all state owned by the previous session. The auth store calls this
     * synchronously whenever logout, expiry or a user/token change happens.
     */
    resetSessionState(): void {
      this.cards = []
      this.loadState = 'idle'
      this.errorMessage = ''
      this.boardRequestId += 1
      this.myCardsEnabled = false
      this.currentUserId = null
      this.currentRole = null
      this.selectedCard = null
      this.detailsOpen = false
      this.editOpen = false
      this.cardDetailsLoadState = 'idle'
      this.cardDetailsError = ''
      this.cardMutationState = 'idle'
      this.cardMutationError = ''
      this.mutationRequestId += 1
      this.createOpen = false
      this.createMutationState = 'idle'
      this.createError = ''
      this.createErrorField = null
      this.createAmbiguous = false
      this.createAmbiguityAcknowledged = false
      this.createSuccessMessage = ''
      this.createRequestId += 1
      this.comments = []
      this.commentsLoadState = 'idle'
      this.commentsError = ''
      this.commentMutationState = 'idle'
      this.commentMutationError = ''
      this.commentAmbiguous = false
      this.commentAmbiguityAcknowledged = false
      this.commentRequestId += 1
      this.detailsRequestId += 1
    },
    /**
     * Identity is injected by the CardsBoard host from the verified auth
     * session (or an explicit prop in isolated tests). Invalid/missing ids and
     * a different user clear the filter instead of keeping another person's
     * My Cards view active.
     */
    setCurrentUserId(userId: unknown): void {
      const next = normalizeUserId(userId)
      const previous = this.currentUserId
      this.currentUserId = next

      if (
        next === null ||
        (previous !== null && previous !== next)
      ) {
        this.myCardsEnabled = false
      }
    },
    /**
     * Role is supplied by the host until the auth-migration batch. Only the
     * three backend roles are accepted; anything else cannot see Next Stage.
     */
    setCurrentRole(role: unknown): void {
      this.currentRole = normalizeRole(role)
    },
    async setMyCardsEnabled(
      enabled: boolean,
      client: ApiClient = apiClient,
    ): Promise<void> {
      if (enabled && !this.canUseMyCards) {
        this.myCardsEnabled = false
        return
      }

      this.myCardsEnabled = enabled
      await this.loadBoard(client)
    },
    /**
     * Read-only board load. The optional client parameter is a seam for tests
     * and future composition; production calls use the shared transport.
     * Latest-request-wins: a response from an older request, filter or session
     * never changes cards, load state or error state.
     */
    async loadBoard(client: ApiClient = apiClient): Promise<void> {
      const authStore = useAuthStore()
      const sessionEpoch = authStore.sessionEpoch
      const requestId = this.boardRequestId + 1
      this.boardRequestId = requestId
      const plan = planCardsRequest(this.myCardsEnabled, this.currentUserId)

      if (plan === null) {
        // Revert to All Cards rather than claiming the board is filtered.
        this.myCardsEnabled = false
      }

      const effectivePlan = plan ?? { mode: 'all' as const }
      const isCurrentRequest = () =>
        this.boardRequestId === requestId &&
        authStore.sessionEpoch === sessionEpoch

      this.loadState = 'loading'
      this.errorMessage = ''

      try {
        const cards = await listCards(
          client,
          effectivePlan.mode === 'mine'
            ? { assignee: effectivePlan.assigneeId }
            : undefined,
        )

        if (!isCurrentRequest()) {
          return
        }

        this.cards = cards
        this.loadState = 'ready'
      } catch (error) {
        if (!isCurrentRequest()) {
          return
        }

        this.cards = []
        this.loadState = 'error'
        this.errorMessage =
          error instanceof ApiError
            ? sanitizeBoardError(error.detail, BOARD_LOAD_ERROR_MESSAGE)
            : BOARD_LOAD_ERROR_MESSAGE
      }
    },
    openCreateCard(): void {
      this.createOpen = true
      if (!this.createAmbiguous) {
        this.createError = ''
      }
      this.createErrorField = null
      this.createSuccessMessage = ''
    },
    closeCreateCard(): void {
      if (this.createMutationState === 'saving') {
        return
      }

      this.createOpen = false
      if (!this.createAmbiguous) {
        this.createError = ''
        this.createErrorField = null
      }
    },
    acknowledgeCreateAmbiguity(acknowledged = true): void {
      if (this.createAmbiguous) {
        this.createAmbiguityAcknowledged = acknowledged
      }
    },
    /**
     * Validate locally, submit through the typed POST /cards wrapper, then
     * refresh the board with the active All Cards/My Cards plan. A saving
     * guard prevents accidental duplicate creation while the request and
     * refresh are in flight.
     */
    async createCard(
      input: CardCreateFields | unknown,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      if (this.createMutationState === 'saving') {
        return false
      }

      if (this.createAmbiguous && !this.createAmbiguityAcknowledged) {
        return false
      }

      const authStore = useAuthStore()
      const sessionEpoch = authStore.sessionEpoch
      const fields: CardCreateFields =
        typeof input === 'object' && input !== null
          ? (input as CardCreateFields)
          : {}
      const plan = planCardCreate(fields)

      if (!plan.ok) {
        this.createRequestId += 1
        this.createMutationState = 'idle'
        this.createAmbiguous = false
        this.createAmbiguityAcknowledged = false
        this.createError = plan.message
        this.createErrorField = plan.field
        this.createSuccessMessage = ''
        return false
      }

      const requestId = this.createRequestId + 1
      this.createRequestId = requestId
      this.createMutationState = 'saving'
      this.createAmbiguous = false
      this.createAmbiguityAcknowledged = false
      this.createError = ''
      this.createErrorField = null
      this.createSuccessMessage = ''

      try {
        await postCard(client, plan.payload)

        if (authStore.sessionEpoch !== sessionEpoch) {
          return false
        }

        if (this.createRequestId === requestId) {
          this.createOpen = false
          this.createAmbiguous = false
          this.createAmbiguityAcknowledged = false
          this.createError = ''
          this.createErrorField = null
          this.createSuccessMessage = CARD_CREATED_MESSAGE
        }

        // Keep the active filter by reusing loadBoard's current plan.
        await this.loadBoard(client)

        if (authStore.sessionEpoch !== sessionEpoch) {
          return false
        }

        if (this.createRequestId === requestId) {
          this.createMutationState = 'idle'
        }

        return true
      } catch (error) {
        if (
          authStore.sessionEpoch === sessionEpoch &&
          this.createRequestId === requestId
        ) {
          this.createMutationState = 'idle'
          if (isAmbiguousTransportFailure(error)) {
            this.createAmbiguous = true
            this.createAmbiguityAcknowledged = false
            this.createError = CARD_CREATE_AMBIGUOUS_MESSAGE
          } else {
            this.createAmbiguous = false
            this.createAmbiguityAcknowledged = false
            this.createError = sanitizeMutationError(
              error,
              CARD_CREATE_ERROR_MESSAGE,
            )
          }
          this.createErrorField = null
          this.createSuccessMessage = ''
        }

        return false
      }
    },
    /**
     * Read-only card selection. Details and comments are fetched through the
     * typed client without touching `cards`, the board order or My Cards, so
     * opening and closing the dialog never reloads or reorders the board.
     */
    async openCardDetails(
      card: Card,
      client: ApiClient = apiClient,
    ): Promise<void> {
      const authStore = useAuthStore()
      const sessionEpoch = authStore.sessionEpoch
      const cardId = card.id
      const requestId = this.detailsRequestId + 1
      this.detailsRequestId = requestId
      this.selectedCard = card
      this.detailsOpen = true
      this.editOpen = false
      this.cardDetailsLoadState = 'loading'
      this.cardDetailsError = ''
      this.mutationRequestId += 1
      this.cardMutationState = 'idle'
      this.cardMutationError = ''
      this.comments = []
      this.commentsLoadState = 'loading'
      this.commentsError = ''
      this.commentRequestId += 1
      this.commentMutationState = 'idle'
      this.commentMutationError = ''
      this.commentAmbiguous = false
      this.commentAmbiguityAcknowledged = false

      const isCurrentRequest = () =>
        this.detailsRequestId === requestId &&
        this.detailsOpen &&
        authStore.sessionEpoch === sessionEpoch

      const loadDetails = async () => {
        try {
          const details = await getCard(client, cardId)

          if (!isCurrentRequest()) {
            return
          }

          this.selectedCard = details
          this.cardDetailsLoadState = 'ready'
        } catch (error) {
          if (!isCurrentRequest()) {
            return
          }

          this.cardDetailsLoadState = 'error'
          this.cardDetailsError = sanitizeRequestError(
            error,
            CARD_DETAILS_LOAD_ERROR_MESSAGE,
          )
        }
      }

      const loadComments = async () => {
        try {
          const comments = await listComments(client, cardId)

          if (!isCurrentRequest()) {
            return
          }

          this.comments = comments
          this.commentsLoadState = 'ready'
        } catch (error) {
          if (!isCurrentRequest()) {
            return
          }

          this.commentsLoadState = 'error'
          this.commentsError = sanitizeRequestError(
            error,
            COMMENTS_LOAD_ERROR_MESSAGE,
          )
        }
      }

      await Promise.all([loadDetails(), loadComments()])
    },
    closeCardDetails(): void {
      // Invalidate any in-flight details/comments/mutation response before clearing.
      this.detailsRequestId += 1
      this.mutationRequestId += 1
      this.detailsOpen = false
      this.editOpen = false
      this.selectedCard = null
      this.cardDetailsLoadState = 'idle'
      this.cardDetailsError = ''
      this.cardMutationState = 'idle'
      this.cardMutationError = ''
      this.comments = []
      this.commentsLoadState = 'idle'
      this.commentsError = ''
      this.commentRequestId += 1
      this.commentMutationState = 'idle'
      this.commentMutationError = ''
      this.commentAmbiguous = false
      this.commentAmbiguityAcknowledged = false
    },
    acknowledgeCommentAmbiguity(acknowledged = true): void {
      if (this.commentAmbiguous) {
        this.commentAmbiguityAcknowledged = acknowledged
      }
    },
    startCardEdit(): void {
      if (!this.selectedCard) {
        return
      }

      this.editOpen = true
      this.cardMutationError = ''
    },
    cancelCardEdit(): void {
      this.editOpen = false
      this.cardMutationError = ''
    },
    async applyCardMutation(
      cardId: number,
      update: UpdateCardRequest,
      fallback: string,
      client: ApiClient,
    ): Promise<boolean> {
      const authStore = useAuthStore()
      const sessionEpoch = authStore.sessionEpoch
      const requestId = this.mutationRequestId + 1
      this.mutationRequestId = requestId
      this.cardMutationState = 'saving'
      this.cardMutationError = ''

      try {
        const updated = await patchCard(client, cardId, update)

        if (authStore.sessionEpoch !== sessionEpoch) {
          return false
        }

        this.cards = this.cards.map((card) =>
          card.id === updated.id ? updated : card,
        )

        if (
          this.detailsOpen &&
          this.selectedCard?.id === updated.id &&
          this.mutationRequestId === requestId
        ) {
          this.selectedCard = updated
        }

        // Refresh with the same My Cards request plan instead of replacing it
        // with an unfiltered load. loadBoard handles its own error state.
        await this.loadBoard(client)

        if (this.mutationRequestId === requestId) {
          this.cardMutationState = 'idle'
        }

        return authStore.sessionEpoch === sessionEpoch
      } catch (error) {
        if (
          authStore.sessionEpoch === sessionEpoch &&
          this.mutationRequestId === requestId
        ) {
          this.cardMutationState = 'idle'
          this.cardMutationError = sanitizeMutationError(error, fallback)
        }

        return false
      }
    },
    async saveCardEdit(
      fields: CardEditFields,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      const card = this.selectedCard

      if (!card) {
        return false
      }

      const plan = planCardEdit(fields)

      if (!plan.ok) {
        this.mutationRequestId += 1
        this.cardMutationState = 'idle'
        this.cardMutationError = plan.message
        return false
      }

      const saved = await this.applyCardMutation(
        card.id,
        plan.payload,
        CARD_SAVE_ERROR_MESSAGE,
        client,
      )

      if (saved && this.selectedCard?.id === card.id) {
        this.editOpen = false
      }

      return saved
    },
    async advanceCard(client: ApiClient = apiClient): Promise<boolean> {
      const card = this.selectedCard

      if (!card) {
        return false
      }

      const decision = nextStageAction(this.currentRole, card.status)

      if (decision.terminal) {
        this.mutationRequestId += 1
        this.cardMutationState = 'idle'
        this.cardMutationError = TERMINAL_STAGE_MESSAGE
        return false
      }

      if (decision.blocked || !decision.visible || !decision.nextStatus) {
        this.mutationRequestId += 1
        this.cardMutationState = 'idle'
        this.cardMutationError = decision.message ?? BLOCKED_STAGE_MESSAGE
        return false
      }

      return this.applyCardMutation(
        card.id,
        { status: decision.nextStatus },
        NEXT_STAGE_ERROR_MESSAGE,
        client,
      )
    },
    /**
     * Save the assignment form using the legacy baseline/planner rules so
     * only one representation reaches PATCH and local validation errors make
     * no request. Assignment PATCH failures keep the card and board untouched.
     */
    async saveCardAssignment(
      input: AssignmentSaveInput | string | number | null | undefined,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      const card = this.selectedCard

      if (!card) {
        return false
      }

      const fields: AssignmentSaveInput = isAssignmentSaveInput(input)
        ? input
        : { accountIdRaw: input }
      const normalizedFields: AssignmentSaveInput = {
        text: 'text' in fields ? fields.text : (card.assignee ?? ''),
        accountIdRaw:
          'accountIdRaw' in fields
            ? fields.accountIdRaw
            : (card.assignee_id ?? ''),
        originalText:
          'originalText' in fields
            ? fields.originalText
            : (card.assignee ?? ''),
        originalAccountId:
          'originalAccountId' in fields
            ? fields.originalAccountId
            : (card.assignee_id ?? null),
      }
      const plan = assignmentSavePlan(normalizedFields)

      if (!plan.payload) {
        this.mutationRequestId += 1
        this.cardMutationState = 'idle'
        this.cardMutationError = plan.message
        return false
      }

      return this.applyCardMutation(
        card.id,
        plan.payload,
        ASSIGNMENT_SAVE_ERROR_MESSAGE,
        client,
      )
    },
    async saveAssignment(
      input: AssignmentSaveInput | string | number | null | undefined,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      return this.saveCardAssignment(input, client)
    },
    async assignCardByAccountId(
      accountIdRaw: unknown,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      return this.saveCardAssignment({ accountIdRaw }, client)
    },
    async assignCard(
      accountIdRaw: unknown,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      return this.saveCardAssignment({ accountIdRaw }, client)
    },
    /**
     * Assign the selected card to the verified viewer identity. A missing or
     * invalid identity is refused locally without a PATCH.
     */
    async assignCardToMe(client: ApiClient = apiClient): Promise<boolean> {
      const card = this.selectedCard

      if (!card) {
        return false
      }

      const plan = assignToMePlan(this.currentUserId)

      if (!plan.payload) {
        this.mutationRequestId += 1
        this.cardMutationState = 'idle'
        this.cardMutationError = plan.message
        return false
      }

      return this.applyCardMutation(
        card.id,
        plan.payload,
        ASSIGNMENT_SAVE_ERROR_MESSAGE,
        client,
      )
    },
    async assignToMe(client: ApiClient = apiClient): Promise<boolean> {
      return this.assignCardToMe(client)
    },
    /**
     * Remove Assignment clears only the active representation; an already
     * unassigned card reports the noop message without a PATCH.
     */
    async removeCardAssignment(client: ApiClient = apiClient): Promise<boolean> {
      const card = this.selectedCard

      if (!card) {
        return false
      }

      const plan = assignmentClearPlan(card)

      if (!plan.payload) {
        this.mutationRequestId += 1
        this.cardMutationState = 'idle'
        this.cardMutationError = plan.message
        return false
      }

      return this.applyCardMutation(
        card.id,
        plan.payload,
        ASSIGNMENT_SAVE_ERROR_MESSAGE,
        client,
      )
    },
    async removeAssignment(client: ApiClient = apiClient): Promise<boolean> {
      return this.removeCardAssignment(client)
    },
    /**
     * Create a comment, then refresh the existing comments list for the same
     * card. A failed refresh still keeps the newly returned comment visible.
     */
    async createComment(
      input: string | { readonly text?: unknown } | unknown,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      const card = this.selectedCard

      if (!card) {
        return false
      }

      if (this.commentAmbiguous && !this.commentAmbiguityAcknowledged) {
        return false
      }

      const authStore = useAuthStore()
      const sessionEpoch = authStore.sessionEpoch
      const rawText =
        typeof input === 'object' && input !== null && 'text' in input
          ? (input as { text?: unknown }).text
          : input
      const plan = planCommentCreate(rawText)

      if (!plan.ok) {
        this.commentRequestId += 1
        this.commentMutationState = 'idle'
        this.commentAmbiguous = false
        this.commentAmbiguityAcknowledged = false
        this.commentMutationError = plan.message
        return false
      }

      const requestId = this.commentRequestId + 1
      const detailsRequestId = this.detailsRequestId
      this.commentRequestId = requestId
      this.commentMutationState = 'saving'
      this.commentAmbiguous = false
      this.commentAmbiguityAcknowledged = false
      this.commentMutationError = ''

      const isCurrentRequest = () =>
        this.detailsOpen &&
        this.selectedCard?.id === card.id &&
        this.detailsRequestId === detailsRequestId &&
        this.commentRequestId === requestId &&
        authStore.sessionEpoch === sessionEpoch

      try {
        const created = await postComment(client, card.id, plan.payload)
        let refreshedComments: Comment[] | null = null

        try {
          refreshedComments = await listComments(client, card.id)
        } catch {
          refreshedComments = null
        }

        if (isCurrentRequest()) {
          if (refreshedComments !== null) {
            this.comments = refreshedComments
          } else if (created) {
            this.comments = [...this.comments, created]
          }

          if (refreshedComments !== null || created) {
            this.commentsLoadState = 'ready'
            this.commentsError = ''
          }

          this.commentMutationState = 'idle'
          this.commentMutationError = ''
          this.commentAmbiguous = false
          this.commentAmbiguityAcknowledged = false
        }

        return authStore.sessionEpoch === sessionEpoch
      } catch (error) {
        if (
          authStore.sessionEpoch === sessionEpoch &&
          this.commentRequestId === requestId
        ) {
          this.commentMutationState = 'idle'
          if (isAmbiguousTransportFailure(error)) {
            this.commentAmbiguous = true
            this.commentAmbiguityAcknowledged = false
            this.commentMutationError = COMMENT_CREATE_AMBIGUOUS_MESSAGE
          } else {
            this.commentAmbiguous = false
            this.commentAmbiguityAcknowledged = false
            this.commentMutationError = sanitizeMutationError(
              error,
              COMMENT_CREATE_ERROR_MESSAGE,
            )
          }
        }

        return false
      }
    },
    async addComment(
      input: string | { readonly text?: unknown } | unknown,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      return this.createComment(input, client)
    },
    async submitComment(
      input: string | { readonly text?: unknown } | unknown,
      client: ApiClient = apiClient,
    ): Promise<boolean> {
      return this.createComment(input, client)
    },
    /**
     * Delete the selected card for admins only. The UI confirms before
     * emitting; this action enforces the role as defense in depth and keeps
     * the active My Cards request plan when refreshing the board.
     */
    async deleteCard(client: ApiClient = apiClient): Promise<boolean> {
      const card = this.selectedCard

      if (!card) {
        return false
      }

      if (!canDeleteCards(this.currentRole)) {
        this.mutationRequestId += 1
        this.cardMutationState = 'idle'
        this.cardMutationError = DELETE_CARD_FORBIDDEN_MESSAGE
        return false
      }

      const authStore = useAuthStore()
      const sessionEpoch = authStore.sessionEpoch
      const requestId = this.mutationRequestId + 1
      this.mutationRequestId = requestId
      this.cardMutationState = 'saving'
      this.cardMutationError = ''

      try {
        await removeCard(client, card.id)

        if (authStore.sessionEpoch !== sessionEpoch) {
          return false
        }

        this.cards = this.cards.filter((item) => item.id !== card.id)

        if (this.selectedCard?.id === card.id) {
          this.closeCardDetails()
        } else if (this.mutationRequestId === requestId) {
          this.cardMutationState = 'idle'
        }

        await this.loadBoard(client)
        return authStore.sessionEpoch === sessionEpoch
      } catch (error) {
        if (
          authStore.sessionEpoch === sessionEpoch &&
          this.mutationRequestId === requestId
        ) {
          this.cardMutationState = 'idle'
          this.cardMutationError = sanitizeMutationError(
            error,
            DELETE_CARD_ERROR_MESSAGE,
          )
        }

        return false
      }
    },
    async deleteSelectedCard(client: ApiClient = apiClient): Promise<boolean> {
      return this.deleteCard(client)
    },
  },
})

export function useCardsStore(pinia?: Pinia) {
  const store = useCardsStoreDefinition(pinia)
  bindAuthSessionReset(store, pinia)
  return store
}
