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
export type ListCommentsResponse = ApiOperationResponse<
  'list_comments_cards__card_id__comments_get',
  200
>

/** GET /cards using the generated OpenAPI contract. */
export function listCards(
  client: ApiClient,
  query?: ListCardsQuery,
): Promise<ListCardsResponse> {
  return client.request<ListCardsResponse>('/cards', { query })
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
