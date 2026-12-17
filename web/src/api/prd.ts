import type {
  ApiClient,
  ApiOperationQuery,
  ApiOperationResponse,
  ApiSchemas,
} from './client'

export type PreviewPrdQuery = ApiOperationQuery<'preview_prd_prd_preview_post'>
export type PreviewPrdResponse = ApiOperationResponse<
  'preview_prd_prd_preview_post',
  200
>
export type PrdDraftCard = ApiSchemas['CardDraftPreview']
export type PrdDuplicateMatch = ApiSchemas['DuplicateMatch']

/**
 * POST /prd/preview using the generated OpenAPI contract.
 *
 * The backend accepts `multipart/form-data` with a single `file` part and an
 * optional `use_ocr` query flag. The shared client forwards FormData unchanged
 * so the browser supplies the multipart boundary, exactly like the legacy
 * `apiFetch` call in `frontend/app.js`.
 */
export function previewPrd(
  client: ApiClient,
  file: File,
  query?: PreviewPrdQuery,
): Promise<PreviewPrdResponse> {
  const body = new FormData()
  body.append('file', file)

  return client.request<PreviewPrdResponse>('/prd/preview', {
    method: 'POST',
    query,
    body,
  })
}
