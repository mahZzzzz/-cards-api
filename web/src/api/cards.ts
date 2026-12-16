import type {
  ApiClient,
  ApiOperationQuery,
  ApiOperationResponse,
} from './client'

export type ListCardsQuery = ApiOperationQuery<'list_cards_cards_get'>
export type ListCardsResponse = ApiOperationResponse<
  'list_cards_cards_get',
  200
>

/** GET /cards using the generated OpenAPI contract. */
export function listCards(
  client: ApiClient,
  query?: ListCardsQuery,
): Promise<ListCardsResponse> {
  return client.request<ListCardsResponse>('/cards', { query })
}
