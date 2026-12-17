import type {
  ApiClient,
  ApiOperationRequestBody,
  ApiOperationResponse,
} from './client'

export type AssistantChatRequest = ApiOperationRequestBody<
  'assistant_chat_assistant_chat_post'
>
export type AssistantChatResponse = ApiOperationResponse<
  'assistant_chat_assistant_chat_post',
  200
>

/** POST /assistant/chat using the generated OpenAPI contract. */
export function chatWithAssistant(
  client: ApiClient,
  message: AssistantChatRequest,
): Promise<AssistantChatResponse> {
  return client.request<AssistantChatResponse>('/assistant/chat', {
    method: 'POST',
    body: message,
  })
}

export const assistantChat = chatWithAssistant
