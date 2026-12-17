import type {
  ApiClient,
  ApiOperationQuery,
  ApiOperationRequestBody,
  ApiOperationResponse,
} from './client'

export type ListCardsQuery = ApiOperationQuery<'list_cards_cards_get'>
export type ListCardsResponse = ApiOperationResponse<
  'list_cards_cards_get',
  200
>
export type CreateCardRequest = ApiOperationRequestBody<
  'create_card_cards_post'
>
export type CreateCardResponse = ApiOperationResponse<
  'create_card_cards_post',
  201
>
export type GetCardResponse = ApiOperationResponse<
  'read_card_cards__card_id__get',
  200
>
export type UpdateCardRequest = ApiOperationRequestBody<
  'update_card_cards__card_id__patch'
>
export type UpdateCardResponse = ApiOperationResponse<
  'update_card_cards__card_id__patch',
  200
>
export type DeleteCardResponse = ApiOperationResponse<
  'delete_card_cards__card_id__delete',
  204
>
export type ListCommentsResponse = ApiOperationResponse<
  'list_comments_cards__card_id__comments_get',
  200
>
export type CreateCommentRequest = ApiOperationRequestBody<
  'create_comment_cards__card_id__comments_post'
>
export type CreateCommentResponse = ApiOperationResponse<
  'create_comment_cards__card_id__comments_post',
  201
>

/** GET /cards using the generated OpenAPI contract. */
export function listCards(
  client: ApiClient,
  query?: ListCardsQuery,
): Promise<ListCardsResponse> {
  return client.request<ListCardsResponse>('/cards', { query })
}

/** POST /cards using the generated OpenAPI contract. */
export function createCard(
  client: ApiClient,
  card: CreateCardRequest,
): Promise<CreateCardResponse> {
  return client.request<CreateCardResponse>('/cards', {
    method: 'POST',
    body: card,
  })
}

/** GET /cards/{card_id} using the generated OpenAPI contract. */
export function getCard(
  client: ApiClient,
  cardId: number,
): Promise<GetCardResponse> {
  const encodedId = encodeURIComponent(String(cardId))
  return client.request<GetCardResponse>(`/cards/${encodedId}`)
}

/** PATCH /cards/{card_id} using the generated OpenAPI contract. */
export function updateCard(
  client: ApiClient,
  cardId: number,
  update: UpdateCardRequest,
): Promise<UpdateCardResponse> {
  const encodedId = encodeURIComponent(String(cardId))
  return client.request<UpdateCardResponse>(`/cards/${encodedId}`, {
    method: 'PATCH',
    body: update,
  })
}

/** DELETE /cards/{card_id} using the generated OpenAPI contract. */
export function deleteCard(
  client: ApiClient,
  cardId: number,
): Promise<DeleteCardResponse> {
  const encodedId = encodeURIComponent(String(cardId))
  return client.request<DeleteCardResponse>(`/cards/${encodedId}`, {
    method: 'DELETE',
  })
}

/** GET /cards/{card_id}/comments using the generated OpenAPI contract. */
export function listComments(
  client: ApiClient,
  cardId: number,
): Promise<ListCommentsResponse> {
  const encodedId = encodeURIComponent(String(cardId))
  return client.request<ListCommentsResponse>(
    `/cards/${encodedId}/comments`,
  )
}

/** POST /cards/{card_id}/comments using the generated OpenAPI contract. */
export function createComment(
  client: ApiClient,
  cardId: number,
  comment: CreateCommentRequest,
): Promise<CreateCommentResponse> {
  const encodedId = encodeURIComponent(String(cardId))
  return client.request<CreateCommentResponse>(
    `/cards/${encodedId}/comments`,
    {
      method: 'POST',
      body: comment,
    },
  )
}
