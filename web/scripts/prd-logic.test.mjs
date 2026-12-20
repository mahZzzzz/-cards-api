import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  ApiError,
  createApiClient,
  isAmbiguousTransportFailure,
} from '../src/api/client.ts'
import { previewPrd } from '../src/api/prd.ts'
import {
  duplicateMatchesView,
  mapPrdPreview,
  planPrdDraftCreate,
  prdAddConfirmationMessage,
  prdAmbiguousCreateMessage,
  prdCreateStatus,
  prdPreviewStatus,
  PRD_CREATE_AMBIGUOUS_MESSAGE,
  PRD_DUPLICATE_MESSAGE,
  PRD_FILE_REQUIRED_MESSAGE,
  PRD_SELECTION_REQUIRED_MESSAGE,
} from '../src/prd/prdPreview.ts'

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

test('previewPrd posts the actual multipart contract with use_ocr', async () => {
  const { client, requests } = fakeClient(() =>
    jsonResponse({ cards: [], ambiguities: [] }),
  )
  const file = new File(['%PDF-1.4'], 'spec.pdf', {
    type: 'application/pdf',
  })

  await previewPrd(client, file, { use_ocr: true })

  assert.equal(requests.length, 1)
  assert.equal(
    requests[0].url,
    'http://cards.test/prd/preview?use_ocr=true',
  )
  assert.equal(requests[0].init.method, 'POST')
  assert.ok(requests[0].init.body instanceof FormData)

  const uploaded = requests[0].init.body.get('file')
  assert.ok(uploaded instanceof File)
  assert.equal(uploaded.name, 'spec.pdf')
  assert.equal(uploaded.type, 'application/pdf')
  assert.equal(uploaded.size, file.size)
  assert.equal(requests[0].init.body.getAll('file').length, 1)

  // The browser owns the multipart boundary; the client must not set JSON.
  assert.equal(requests[0].init.headers['Content-Type'], undefined)
  assert.equal(requests[0].init.headers.Authorization, undefined)
})

test('previewPrd sends use_ocr=false when OCR is not selected', async () => {
  const { client, requests } = fakeClient(() =>
    jsonResponse({ cards: [], ambiguities: [] }),
  )
  const file = new File(['%PDF-1.4'], 'plain.pdf', {
    type: 'application/pdf',
  })

  await previewPrd(client, file, { use_ocr: false })

  assert.equal(
    requests[0].url,
    'http://cards.test/prd/preview?use_ocr=false',
  )
})

test('mapPrdPreview maps only the supported draft fields and ambiguities', () => {
  const model = mapPrdPreview({
    cards: [
      {
        title: 'کارت فارسی\u200c',
        goal: 'هدف کارت',
        prd_section: 'بخش اول',
        acceptance_criteria: ['اول', 'دوم'],
        dependencies: ['API'],
        possible_duplicate: true,
        duplicate_matches: [
          { id: 7, title: 'Existing card', similarity: 0.876 },
        ],
      },
    ],
    ambiguities: ['چه کسی مالک است؟'],
  })

  assert.equal(model.drafts.length, 1)
  assert.deepEqual(Object.keys(model.drafts[0]).sort(), [
    'acceptanceCriteria',
    'dependencies',
    'duplicateNotice',
    'goal',
    'id',
    'prdSection',
    'title',
  ])
  assert.equal(model.drafts[0].id, 0)
  assert.equal(model.drafts[0].title, 'کارت فارسی\u200c')
  assert.equal(model.drafts[0].goal, 'هدف کارت')
  assert.equal(model.drafts[0].prdSection, 'بخش اول')
  assert.deepEqual(model.drafts[0].acceptanceCriteria, ['اول', 'دوم'])
  assert.deepEqual(model.drafts[0].dependencies, ['API'])
  assert.equal(
    model.drafts[0].duplicateNotice.message,
    'Possible duplicate — review before adding',
  )
  assert.deepEqual(model.drafts[0].duplicateNotice.matches, [
    { title: 'Existing card', score: '0.88' },
  ])
  assert.deepEqual(model.ambiguities, ['چه کسی مالک است؟'])
})

test('mapPrdPreview keeps every draft even when duplicates are flagged', () => {
  const model = mapPrdPreview({
    cards: [
      {
        title: 'Draft one',
        goal: 'Goal one',
        prd_section: 'Section one',
        acceptance_criteria: [],
        dependencies: [],
        possible_duplicate: true,
        duplicate_matches: [
          { id: 1, title: 'Existing one', similarity: 0.9 },
        ],
      },
      {
        title: 'Draft two',
        goal: 'Goal two',
        prd_section: 'Section two',
        acceptance_criteria: [],
        dependencies: [],
        possible_duplicate: true,
        duplicate_matches: [
          { id: 2, title: 'Existing two', similarity: 0.91 },
        ],
      },
    ],
  })

  assert.deepEqual(
    model.drafts.map((draft) => draft.id),
    [0, 1],
  )
  assert.ok(model.drafts.every((draft) => draft.duplicateNotice !== null))
})

test('mapPrdPreview tolerates missing optional arrays', () => {
  const model = mapPrdPreview({
    cards: [
      {
        title: 'Draft',
        goal: 'Goal',
        prd_section: 'Section',
        acceptance_criteria: [],
        dependencies: [],
        possible_duplicate: false,
      },
    ],
  })

  assert.equal(model.drafts[0].duplicateNotice, null)
  assert.deepEqual(model.ambiguities, [])
})

test('duplicateMatchesView keeps the legacy advisory wording and order', () => {
  const view = duplicateMatchesView([
    { id: 1, title: 'First existing card', similarity: 0.9 },
    { id: 2, title: 'Second existing card', similarity: 1 },
  ])

  assert.equal(view.message, PRD_DUPLICATE_MESSAGE)
  assert.equal(
    view.message,
    'Possible duplicate \u2014 review before adding',
  )
  assert.deepEqual(view.matches, [
    { title: 'First existing card', score: '0.90' },
    { title: 'Second existing card', score: '1.00' },
  ])
})

test('duplicate scores are formatted to two decimals or omitted safely', () => {
  const view = duplicateMatchesView([
    { title: 'Rounded', similarity: 0.876 },
    { title: 'String score', similarity: '0.87' },
    { title: 'Infinite score', similarity: Number.POSITIVE_INFINITY },
  ])

  assert.deepEqual(view.matches, [
    { title: 'Rounded', score: '0.88' },
    { title: 'String score', score: null },
    { title: 'Infinite score', score: null },
  ])
})

test('duplicateMatchesView hides empty input and skips unusable entries', () => {
  for (const value of [undefined, null, [], 'matches', {}, 0]) {
    assert.equal(duplicateMatchesView(value), null)
  }

  const view = duplicateMatchesView([
    null,
    'not-an-object',
    { id: 1, similarity: 0.9 },
    { id: 2, title: '   ', similarity: 0.9 },
    { id: 3, title: '  Kept card  ', similarity: 0.9 },
  ])

  assert.deepEqual(view.matches, [{ title: 'Kept card', score: '0.90' }])
})

test('duplicate notice keeps Persian and hostile titles as plain text', () => {
  const hostile = '<img src=x onerror=alert(1)>'
  const view = duplicateMatchesView([
    { title: 'کارت موجود\u200c', similarity: 0.89 },
    { title: hostile, similarity: 0.91 },
  ])

  assert.equal(view.matches[0].title, 'کارت موجود\u200c')
  assert.equal(view.matches[0].score, '0.89')
  assert.equal(view.matches[1].title, hostile)
  assert.ok(!view.message.includes('<'))
  assert.ok(!view.message.includes('>'))
})

test('duplicateMatchesView does not mutate its input', () => {
  const matches = [
    { id: 1, title: '  Existing card  ', similarity: 0.87 },
  ]
  const snapshot = JSON.stringify(matches)

  duplicateMatchesView(matches)

  assert.equal(JSON.stringify(matches), snapshot)
})

test('planPrdDraftCreate mirrors the legacy card payload and truncation', () => {
  const payload = planPrdDraftCreate({
    id: 0,
    title: '  کارت فارسی\u200c  ',
    goal: 'هدف فارسی\u200c',
    prdSection: 'بخش اول',
    acceptanceCriteria: ['اول', 'دوم'],
    dependencies: [],
    duplicateNotice: null,
  })

  assert.deepEqual(payload, {
    title: 'کارت فارسی\u200c',
    description:
      'Goal: هدف فارسی\u200c\n\n' +
      'Acceptance Criteria:\n- اول\n- دوم\n\n' +
      'Dependencies: None\n' +
      'Source: بخش اول',
  })

  const truncated = planPrdDraftCreate({
    id: 1,
    title: 'Long',
    goal: 'Goal',
    prdSection: 'Section',
    acceptanceCriteria: ['x'.repeat(2000)],
    dependencies: ['A', 'B'],
    duplicateNotice: null,
  })
  assert.equal(truncated.description.length, 1000)
  assert.ok(truncated.description.startsWith('Goal: Goal'))
})

test('status helpers preserve the legacy wording', () => {
  assert.equal(prdPreviewStatus(3), '3 draft cards generated successfully.')
  assert.equal(
    prdCreateStatus(2, 1),
    '2 cards added to the board. 1 cards failed.',
  )
  assert.equal(
    prdAddConfirmationMessage(4),
    'Add 4 selected cards to the board?',
  )
  assert.equal(PRD_FILE_REQUIRED_MESSAGE, 'Please select a PDF file.')
  assert.equal(PRD_SELECTION_REQUIRED_MESSAGE, 'Please select at least one card.')
})

test('transport ambiguity classification separates network failures from HTTP errors', () => {
  assert.equal(isAmbiguousTransportFailure(new TypeError('fetch failed')), true)
  assert.equal(isAmbiguousTransportFailure(new Error('socket lost')), true)
  assert.equal(isAmbiguousTransportFailure(new ApiError(422, { detail: 'invalid' })), false)
  assert.equal(isAmbiguousTransportFailure(new ApiError(403, { detail: 'denied' })), false)
  assert.equal(isAmbiguousTransportFailure(new ApiError(500, { detail: 'boom' })), false)
  assert.equal(isAmbiguousTransportFailure(new ApiError(408, { detail: 'timeout' })), true)
  assert.equal(isAmbiguousTransportFailure(new ApiError(502, { detail: 'bad gateway' })), true)
  assert.equal(isAmbiguousTransportFailure(new ApiError(503, { detail: 'unavailable' })), true)
  assert.equal(isAmbiguousTransportFailure(new ApiError(504, { detail: 'gateway timeout' })), true)
})

test('ambiguous PRD create wording warns that a card may already exist', () => {
  assert.equal(
    PRD_CREATE_AMBIGUOUS_MESSAGE,
    'The connection was lost after the request was sent. ' +
      'A selected card may already have been added. ' +
      'Check the board before trying again.',
  )
  assert.equal(prdAmbiguousCreateMessage(0), PRD_CREATE_AMBIGUOUS_MESSAGE)
  assert.equal(
    prdAmbiguousCreateMessage(2),
    '2 cards were added before the connection was lost. ' +
      'A selected card may already have been added. ' +
      'Check the board before trying again.',
  )
})
