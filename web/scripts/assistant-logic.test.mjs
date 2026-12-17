import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ApiError, createApiClient } from '../src/api/client.ts'
import {
  assistantChat,
  chatWithAssistant,
} from '../src/api/assistant.ts'
import {
  ASSISTANT_ERROR_MESSAGE,
  ASSISTANT_UNSUPPORTED_PROPOSAL_MESSAGE,
  describeProposal,
  executeProposalConfirmation,
  mapAssistantProposal,
  mapAssistantReply,
  normalizeAssistantPrompt,
  planProposalConfirmation,
  sanitizeAssistantError,
} from '../src/assistant/assistant.ts'

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function fakeClient(respond) {
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      requests.push({ url: String(url), init })
      return respond(url, init)
    },
  })
  return { client, requests }
}

test('chatWithAssistant posts the exact /assistant/chat request contract', async () => {
  const responseBody = {
    reply: 'پاسخ\u200c assistant',
    proposal: {
      action: 'create_card',
      title: 'کارت\u200cجدید',
      description: 'توضیح',
      assignee: 'کاربر',
    },
  }
  const { client, requests } = fakeClient(() => jsonResponse(responseBody))
  const message = {
    message: 'کارت جدید بساز\u200c',
  }

  const result = await chatWithAssistant(client, message)

  assert.equal(assistantChat, chatWithAssistant)
  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, 'http://cards.test/assistant/chat')
  assert.equal(requests[0].init.method, 'POST')
  assert.equal(requests[0].init.headers['Content-Type'], 'application/json')
  assert.equal(requests[0].init.headers.Authorization, undefined)
  assert.deepEqual(JSON.parse(requests[0].init.body), message)
  assert.deepEqual(result, responseBody)
})

test('mapAssistantReply preserves reply text and proposal fields unchanged', () => {
  const proposal = {
    action: 'add_comment',
    card_id: 9,
    author: 'مریم\u200c',
    text: '<b>نظر</b>',
  }
  const mapped = mapAssistantReply({
    reply: 'می\u200cتوانم کمک کنم\u200c.',
    proposal,
  })

  assert.equal(mapped.reply, 'می\u200cتوانم کمک کنم\u200c.')
  assert.deepEqual(mapped.proposal, proposal)

  const withoutProposal = mapAssistantReply({ reply: 'پاسخ' })
  assert.equal(withoutProposal.proposal, null)

  const missingReply = mapAssistantReply({ proposal })
  assert.equal(missingReply.reply, '')
})

test('mapAssistantProposal keeps own fields and rejects non-object values', () => {
  const source = { action: 'move_card', card_id: 4, status: 'review' }
  const mapped = mapAssistantProposal(source)

  assert.deepEqual(mapped, source)
  assert.notEqual(mapped, source)
  assert.equal(mapAssistantProposal(null), null)
  assert.equal(mapAssistantProposal(undefined), null)
  assert.equal(mapAssistantProposal('proposal'), null)
  assert.equal(mapAssistantProposal([]), null)
  assert.equal(mapAssistantProposal(0), null)
})

test('describeProposal preserves legacy wording for supported actions', () => {
  assert.equal(
    describeProposal({
      action: 'create_card',
      title: 'کارت فارسی\u200c',
      description: '',
    }),
    'Create a card titled "کارت فارسی\u200c".',
  )
  assert.equal(
    describeProposal({
      action: 'move_card',
      card_id: 12,
      status: 'in_progress',
    }),
    'Move card #12 to "in progress".',
  )
  assert.equal(
    describeProposal({
      action: 'add_comment',
      card_id: 7,
      author: 'علی\u200c',
      text: 'comment',
    }),
    'Add a comment by علی\u200c to card #7.',
  )
  assert.equal(
    describeProposal({ action: 'unknown_action' }),
    'Apply this proposed change.',
  )
  assert.equal(
    describeProposal(null),
    'Apply this proposed change.',
  )
})

test('normalizeAssistantPrompt trims while preserving Persian and ZWNJ', () => {
  assert.equal(
    normalizeAssistantPrompt('  می\u200cخواهم کارت بسازم\u200c  '),
    'می\u200cخواهم کارت بسازم\u200c',
  )
  assert.equal(normalizeAssistantPrompt('   '), '')
  assert.equal(normalizeAssistantPrompt(null), '')
  assert.equal(normalizeAssistantPrompt(42), '')
})

test('planProposalConfirmation maps supported proposals to exact legacy payloads', () => {
  assert.deepEqual(
    planProposalConfirmation({
      action: 'create_card',
      title: 'کارت\u200cجدید',
      description: 'توضیح\u200c',
      assignee: 'سارا\u200c',
    }),
    {
      ok: true,
      action: 'create_card',
      payload: {
        title: 'کارت\u200cجدید',
        description: 'توضیح\u200c',
        assignee: 'سارا\u200c',
      },
    },
  )

  assert.deepEqual(
    planProposalConfirmation({
      action: 'create_card',
      title: 'No extras',
    }),
    {
      ok: true,
      action: 'create_card',
      payload: { title: 'No extras', description: '' },
    },
  )

  assert.deepEqual(
    planProposalConfirmation({
      action: 'create_card',
      title: 'Empty assignee',
      description: '',
      assignee: '',
    }),
    {
      ok: true,
      action: 'create_card',
      payload: { title: 'Empty assignee', description: '' },
    },
  )

  assert.deepEqual(
    planProposalConfirmation({
      action: 'move_card',
      card_id: 12,
      status: 'in_progress',
    }),
    {
      ok: true,
      action: 'move_card',
      cardId: 12,
      payload: { status: 'in_progress' },
    },
  )

  assert.deepEqual(
    planProposalConfirmation({
      action: 'add_comment',
      card_id: 7,
      author: 'علی\u200c',
      text: 'نظر\u200c تازه',
    }),
    {
      ok: true,
      action: 'add_comment',
      cardId: 7,
      payload: { text: 'نظر\u200c تازه' },
    },
  )
})

test('planProposalConfirmation rejects unsupported and incomplete proposals locally', () => {
  for (const proposal of [
    null,
    undefined,
    {},
    { action: 'delete_card', card_id: 1 },
    { action: 'move_card', card_id: 0, status: 'review' },
    { action: 'move_card', card_id: '1', status: 'review' },
    { action: 'move_card', card_id: 1, status: 5 },
    { action: 'add_comment', card_id: 1 },
    { action: 'create_card', title: 5 },
  ]) {
    assert.deepEqual(planProposalConfirmation(proposal), {
      ok: false,
      message: ASSISTANT_UNSUPPORTED_PROPOSAL_MESSAGE,
    })
  }
})

test('executeProposalConfirmation uses only the existing card endpoints and payloads', async () => {
  const calls = []
  const client = {
    async request(path, options = {}) {
      calls.push({ path, options })
      return {}
    },
  }
  const createPlan = planProposalConfirmation({
    action: 'create_card',
    title: 'کارت\u200c',
    description: 'توضیح',
    assignee: 'علی\u200c',
  })
  const movePlan = planProposalConfirmation({
    action: 'move_card',
    card_id: 4,
    status: 'review',
  })
  const commentPlan = planProposalConfirmation({
    action: 'add_comment',
    card_id: 9,
    author: 'مریم\u200c',
    text: 'سلام\u200c',
  })
  assert.ok(createPlan.ok && movePlan.ok && commentPlan.ok)

  await executeProposalConfirmation(createPlan, client)
  await executeProposalConfirmation(movePlan, client)
  await executeProposalConfirmation(commentPlan, client)

  assert.deepEqual(calls, [
    {
      path: '/cards',
      options: {
        method: 'POST',
        body: {
          title: 'کارت\u200c',
          description: 'توضیح',
          assignee: 'علی\u200c',
        },
      },
    },
    {
      path: '/cards/4',
      options: { method: 'PATCH', body: { status: 'review' } },
    },
    {
      path: '/cards/9/comments',
      options: { method: 'POST', body: { text: 'سلام\u200c' } },
    },
  ])
})

test('sanitizeAssistantError exposes safe client details and hides server failures', () => {
  assert.equal(
    sanitizeAssistantError(
      new ApiError(422, { detail: 'Message cannot be empty' }),
    ),
    'Message cannot be empty',
  )
  assert.equal(
    sanitizeAssistantError(
      new ApiError(422, {
        detail: [
          { msg: ' پیام <b>نامعتبر\u0000 ' },
          { msg: 'دوباره تلاش کنید' },
        ],
      }),
    ),
    'پیام <b>نامعتبر ; دوباره تلاش کنید',
  )
  assert.equal(
    sanitizeAssistantError(
      new ApiError(503, { detail: 'Traceback token=secret' }),
    ),
    ASSISTANT_ERROR_MESSAGE,
  )
  assert.equal(
    sanitizeAssistantError(new TypeError('fetch failed token=secret')),
    ASSISTANT_ERROR_MESSAGE,
  )
  assert.ok(!sanitizeAssistantError(new ApiError(500, { detail: 'secret' })).includes('secret'))
})
