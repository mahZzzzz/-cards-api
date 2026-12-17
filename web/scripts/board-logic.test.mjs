import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  BOARD_COLUMNS,
  groupCardsByStatus,
  MY_CARDS_UNAVAILABLE_MESSAGE,
  myCardsStatusMessage,
  normalizeUserId,
  planCardsRequest,
  sanitizeBoardError,
} from '../src/board/board.ts'
import {
  assignmentClearPlan,
  assignmentDisplay,
  assignmentSavePlan,
  assignToMePlan,
  canDeleteCards,
  CARD_DELETE_CONFIRMATION_MESSAGE,
  CARD_EDIT_VALIDATION_MESSAGE,
  COMMENT_MAX_LENGTH,
  COMMENT_TOO_LONG_MESSAGE,
  COMMENT_VALIDATION_MESSAGE,
  confirmCardDelete,
  formatCardDescription,
  formatCardStatus,
  getFocusableElements,
  isBackdropClick,
  isEscapeKey,
  nextFocusIndex,
  nextStageAction,
  normalizeRole,
  planCardEdit,
  planCommentCreate,
} from '../src/board/cardDetails.ts'
import {
  CARD_CREATE_VALIDATION_MESSAGE,
  planCardCreate,
} from '../src/board/cardCreate.ts'

function card(id, status, title, description = '') {
  return { id, status, title, description }
}

test('board columns keep the five vanilla columns, order and labels', () => {
  assert.deepEqual(
    BOARD_COLUMNS.map((column) => [column.status, column.label]),
    [
      ['spec', 'Specification'],
      ['ready', 'Ready'],
      ['in_progress', 'In Progress'],
      ['review', 'Review'],
      ['done', 'Done'],
    ],
  )
})

test('groups every card into its status column without changing server order', () => {
  const cards = [
    card(7, 'spec', 'Spec second in server list', ''),
    card(2, 'ready', 'Ready first'),
    card(5, 'spec', 'Spec first in server list', 'Spec description'),
    card(9, 'done', 'Done card'),
    card(1, 'review', 'Review card'),
    card(3, 'in_progress', 'In progress card'),
  ]

  const groups = groupCardsByStatus(cards)

  assert.deepEqual(
    groups.map((group) => group.column.status),
    ['spec', 'ready', 'in_progress', 'review', 'done'],
  )
  assert.deepEqual(
    groups.map((group) => group.cards.map((item) => item.id)),
    [[7, 5], [2], [3], [1], [9]],
  )
  assert.equal(groups[0].cards[1].description, 'Spec description')
})

test('grouping returns all five empty columns for an empty board', () => {
  const groups = groupCardsByStatus([])

  assert.equal(groups.length, 5)
  assert.ok(groups.every((group) => group.cards.length === 0))
})

test('grouping ignores unknown statuses and never mutates the input', () => {
  const cards = Object.freeze([
    Object.freeze(card(1, 'spec', 'Known')),
    Object.freeze(card(2, 'archived', 'Unknown status')),
  ])

  const groups = groupCardsByStatus(cards)

  assert.deepEqual(
    groups.flatMap((group) => group.cards.map((item) => item.id)),
    [1],
  )
  assert.equal(cards.length, 2)
})

test('sanitizeBoardError uses plain server details and strips control characters', () => {
  assert.equal(
    sanitizeBoardError('  Admins only\u0000\u001f\u007f  ', 'Fallback'),
    'Admins only',
  )
  assert.equal(sanitizeBoardError('x'.repeat(400), 'Fallback').length, 300)
})

test('sanitizeBoardError renders pydantic-style detail arrays as text', () => {
  assert.equal(
    sanitizeBoardError(
      [{ msg: 'Field required' }, { msg: 'Bad status' }, { other: 1 }],
      'Fallback',
    ),
    'Field required; Bad status; {"other":1}',
  )
})

test('sanitizeBoardError falls back for missing or generic details', () => {
  assert.equal(sanitizeBoardError(undefined, 'Fallback'), 'Fallback')
  assert.equal(sanitizeBoardError(null, 'Fallback'), 'Fallback')
  assert.equal(sanitizeBoardError('', 'Fallback'), 'Fallback')
  assert.equal(sanitizeBoardError('  \u0007 ', 'Fallback'), 'Fallback')
  assert.equal(sanitizeBoardError('HTTP 403', 'Fallback'), 'Fallback')
  assert.equal(sanitizeBoardError({ detail: 'nested' }, 'Fallback'), 'Fallback')
})

test('My Cards request plan uses only a valid positive integer identity', () => {
  assert.deepEqual(planCardsRequest(false, 7), { mode: 'all' })
  assert.deepEqual(planCardsRequest(true, 7), { mode: 'mine', assigneeId: 7 })
  assert.equal(planCardsRequest(true, null), null)
  assert.equal(planCardsRequest(true, undefined), null)
  assert.equal(planCardsRequest(true, 0), null)
  assert.equal(planCardsRequest(true, -2), null)
  assert.equal(planCardsRequest(true, 1.5), null)
  assert.equal(planCardsRequest(true, '7'), null)
  assert.equal(normalizeUserId(12), 12)
  assert.equal(normalizeUserId('12'), null)
})

test('My Cards status message reports empty and non-empty assigned boards', () => {
  assert.equal(
    myCardsStatusMessage(7, 0),
    'My Cards: no cards are assigned to account #7.',
  )
  assert.equal(
    myCardsStatusMessage(7, 3),
    'My Cards: showing 3 assigned card(s) for account #7.',
  )
  assert.ok(MY_CARDS_UNAVAILABLE_MESSAGE.includes('sign in again'))
})

test('card details formatting mirrors read-only vanilla behavior', () => {
  assert.equal(formatCardStatus('in_progress'), 'in progress')
  assert.equal(formatCardStatus('review'), 'review')
  assert.equal(formatCardDescription(''), 'No description')
  assert.equal(formatCardDescription('توضیح فارسی'), 'توضیح فارسی')

  assert.equal(assignmentDisplay(null), 'Unassigned')
  assert.equal(
    assignmentDisplay({ ...card(1, 'spec', 'T'), assignee_id: 7 }),
    'Account #7',
  )
  assert.equal(
    assignmentDisplay({ ...card(1, 'spec', 'T'), assignee_id: 7 }, 7),
    'Account #7 (you)',
  )
  assert.equal(
    assignmentDisplay({
      ...card(1, 'spec', 'T'),
      assignee: 'Legacy <b>name</b>',
      assignee_id: 7,
    }),
    'Account #7 (legacy text: "Legacy <b>name</b>")',
  )
  assert.equal(
    assignmentDisplay({
      ...card(1, 'spec', 'T'),
      assignee: 'علی',
    }),
    'علی',
  )
})

test('modal keyboard helpers wrap focus and detect Escape/backdrop', () => {
  assert.equal(nextFocusIndex(0, 0, false), -1)
  assert.equal(nextFocusIndex(3, 0, false), 1)
  assert.equal(nextFocusIndex(3, 2, false), 0)
  assert.equal(nextFocusIndex(3, 0, true), 2)
  assert.equal(nextFocusIndex(3, 2, true), 1)
  assert.equal(nextFocusIndex(3, -1, false), 0)
  assert.equal(nextFocusIndex(3, -1, true), 2)

  assert.equal(isEscapeKey('Escape'), true)
  assert.equal(isEscapeKey('Esc'), false)
  assert.equal(isEscapeKey('Enter'), false)

  const backdrop = {}
  const dialog = {}
  assert.equal(isBackdropClick(backdrop, backdrop), true)
  assert.equal(isBackdropClick(dialog, backdrop), false)
  assert.equal(isBackdropClick(null, backdrop), false)
})

test('modal focus containment ignores hidden controls', () => {
  function element(attrs = {}) {
    return {
      hasAttribute(name) {
        return Object.prototype.hasOwnProperty.call(attrs, name)
      },
      getAttribute(name) {
        return attrs[name] ?? null
      },
    }
  }

  const visible = element()
  const hidden = element({ hidden: '' })
  const ariaHidden = element({ 'aria-hidden': 'true' })
  const root = {
    querySelectorAll: () => [visible, hidden, ariaHidden],
  }

  assert.deepEqual(getFocusableElements(root), [visible])
})

test('Next Stage mirrors the five-status workflow for human roles', () => {
  const expected = {
    spec: 'ready',
    ready: 'in_progress',
    in_progress: 'review',
    review: 'done',
  }

  for (const role of ['admin', 'member']) {
    for (const [status, nextStatus] of Object.entries(expected)) {
      assert.deepEqual(nextStageAction(role, status), {
        visible: true,
        nextStatus,
        terminal: false,
        blocked: false,
        message: null,
      })
    }

    assert.deepEqual(nextStageAction(role, 'done'), {
      visible: true,
      nextStatus: null,
      terminal: true,
      blocked: false,
      message: null,
    })
  }
})

test('Next Stage preserves agent denials and unknown role/status handling', () => {
  assert.deepEqual(nextStageAction('agent', 'spec'), {
    visible: false,
    nextStatus: 'ready',
    terminal: false,
    blocked: true,
    message: 'Agents cannot approve specs. A human must move this card to Ready.',
  })
  assert.deepEqual(nextStageAction('agent', 'review'), {
    visible: false,
    nextStatus: 'done',
    terminal: false,
    blocked: true,
    message:
      'Agents cannot move cards to Done. A human must validate and close this card.',
  })
  assert.deepEqual(nextStageAction('agent', 'ready'), {
    visible: true,
    nextStatus: 'in_progress',
    terminal: false,
    blocked: false,
    message: null,
  })
  assert.deepEqual(nextStageAction('agent', 'in_progress'), {
    visible: true,
    nextStatus: 'review',
    terminal: false,
    blocked: false,
    message: null,
  })
  assert.deepEqual(nextStageAction('agent', 'done'), {
    visible: true,
    nextStatus: null,
    terminal: true,
    blocked: false,
    message: null,
  })
  assert.deepEqual(nextStageAction(null, 'spec'), {
    visible: false,
    nextStatus: null,
    terminal: false,
    blocked: true,
    message: null,
  })
  assert.deepEqual(nextStageAction('owner', 'ready'), {
    visible: false,
    nextStatus: null,
    terminal: false,
    blocked: true,
    message: null,
  })
  assert.deepEqual(nextStageAction('member', 'archived'), {
    visible: true,
    nextStatus: null,
    terminal: true,
    blocked: false,
    message: null,
  })
  assert.equal(normalizeRole('admin'), 'admin')
  assert.equal(normalizeRole('member'), 'member')
  assert.equal(normalizeRole('agent'), 'agent')
  assert.equal(normalizeRole('owner'), null)
  assert.equal(normalizeRole(null), null)
})

test('edit validation trims and preserves Persian text while enforcing limits', () => {
  assert.deepEqual(
    planCardEdit({
      title: '  کارت فارسی\u200c  ',
      description: ' توضیح فارسی ',
    }),
    {
      ok: true,
      payload: {
        title: 'کارت فارسی\u200c',
        description: 'توضیح فارسی',
      },
    },
  )
  assert.deepEqual(planCardEdit({ title: 'Card', description: '' }), {
    ok: true,
    payload: { title: 'Card', description: '' },
  })
  assert.deepEqual(
    planCardEdit({ title: 'x'.repeat(100), description: 'y'.repeat(1000) }),
    {
      ok: true,
      payload: { title: 'x'.repeat(100), description: 'y'.repeat(1000) },
    },
  )

  for (const fields of [
    { title: '', description: 'ok' },
    { title: '   ', description: 'ok' },
    { title: null, description: 'ok' },
    { title: 'x'.repeat(101), description: 'ok' },
    { title: 'ok', description: 'y'.repeat(1001) },
  ]) {
    assert.deepEqual(planCardEdit(fields), {
      ok: false,
      message: CARD_EDIT_VALIDATION_MESSAGE,
    })
  }
})

test('assignment save plan mirrors legacy conflict, invalid-id, switch and noop rules', () => {
  assert.deepEqual(
    assignmentSavePlan({
      text: '',
      accountIdRaw: '',
      originalText: '',
      originalAccountId: null,
    }),
    {
      mode: 'noop',
      payload: null,
      message: 'Nothing to change - edit a name or an account ID.',
    },
  )
  assert.deepEqual(
    assignmentSavePlan({
      text: 'علی',
      accountIdRaw: '4',
      originalText: '',
      originalAccountId: null,
    }),
    {
      mode: 'conflict',
      payload: null,
      message:
        "Cannot set both 'assignee' and 'assignee_id' - use one " +
        'assignment form at a time.',
    },
  )
  assert.deepEqual(
    assignmentSavePlan({
      text: '',
      accountIdRaw: '0',
      originalText: '',
      originalAccountId: null,
    }),
    {
      mode: 'invalid-id',
      payload: null,
      message: 'Account ID must be a positive whole number.',
    },
  )
  assert.deepEqual(
    assignmentSavePlan({
      text: '',
      accountIdRaw: 'not-a-number',
      originalText: '',
      originalAccountId: null,
    }),
    {
      mode: 'invalid-id',
      payload: null,
      message: 'Account ID must be a positive whole number.',
    },
  )
  assert.deepEqual(
    assignmentSavePlan({
      text: 'Legacy name',
      accountIdRaw: '4',
      originalText: 'Legacy name',
      originalAccountId: null,
    }),
    { mode: 'identity', payload: { assignee_id: 4 } },
  )
  assert.deepEqual(
    assignmentSavePlan({
      text: '  نام فارسی  ',
      accountIdRaw: '',
      originalText: '',
      originalAccountId: null,
    }),
    { mode: 'legacy', payload: { assignee: 'نام فارسی' } },
  )
  assert.deepEqual(
    assignmentSavePlan({
      text: '   ',
      accountIdRaw: '',
      originalText: 'Legacy name',
      originalAccountId: null,
    }),
    {
      mode: 'noop',
      payload: null,
      message: 'To clear the assignment, use Remove Assignment.',
    },
  )
})

test('assign-to-me accepts only the verified positive integer identity', () => {
  assert.deepEqual(assignToMePlan(7), {
    mode: 'identity',
    payload: { assignee_id: 7 },
    assigneeId: 7,
  })
  for (const value of [null, undefined, 0, -1, 1.5, '7', {}, true]) {
    assert.deepEqual(assignToMePlan(value), {
      mode: 'unavailable',
      payload: null,
      message:
        'Your verified account identity is unavailable. Please sign in again.',
    })
  }
})

test('assignment clear plan clears only the active representation', () => {
  assert.deepEqual(
    assignmentClearPlan({
      ...card(1, 'spec', 'T'),
      assignee: 'Legacy',
      assignee_id: 7,
    }),
    { mode: 'identity', payload: { assignee_id: null } },
  )
  assert.deepEqual(
    assignmentClearPlan({
      ...card(1, 'spec', 'T'),
      assignee: 'Legacy name',
      assignee_id: null,
    }),
    { mode: 'legacy', payload: { assignee: null } },
  )
  assert.deepEqual(
    assignmentClearPlan({
      ...card(1, 'spec', 'T'),
      assignee: null,
      assignee_id: null,
    }),
    {
      mode: 'noop',
      payload: null,
      message: 'This card is already unassigned.',
    },
  )
})

test('comment validation trims Persian text and enforces backend bounds', () => {
  assert.deepEqual(planCommentCreate('  نظر فارسی\u200c  '), {
    ok: true,
    payload: { text: 'نظر فارسی\u200c' },
  })
  assert.deepEqual(planCommentCreate('x'.repeat(COMMENT_MAX_LENGTH)), {
    ok: true,
    payload: { text: 'x'.repeat(COMMENT_MAX_LENGTH) },
  })
  for (const value of ['', '   \n\t', null, undefined, 42]) {
    assert.deepEqual(planCommentCreate(value), {
      ok: false,
      message: COMMENT_VALIDATION_MESSAGE,
    })
  }
  assert.deepEqual(planCommentCreate('x'.repeat(COMMENT_MAX_LENGTH + 1)), {
    ok: false,
    message: COMMENT_TOO_LONG_MESSAGE,
  })
})

test('card creation trims title and description while preserving Persian and ZWNJ', () => {
  assert.deepEqual(
    planCardCreate({
      title: '  کارت فارسی\u200c  ',
      description: '  توضیح فارسی\u200c  ',
    }),
    {
      ok: true,
      payload: {
        title: 'کارت فارسی\u200c',
        description: 'توضیح فارسی\u200c',
      },
    },
  )
  assert.deepEqual(planCardCreate({ title: 'Card', description: '' }), {
    ok: true,
    payload: { title: 'Card', description: '' },
  })
  assert.deepEqual(planCardCreate({ title: 'Card' }), {
    ok: true,
    payload: { title: 'Card', description: '' },
  })
  assert.deepEqual(
    planCardCreate({ title: 'x'.repeat(100), description: 'y'.repeat(1000) }),
    {
      ok: true,
      payload: { title: 'x'.repeat(100), description: 'y'.repeat(1000) },
    },
  )
})

test('card creation validates required title and backend length bounds', () => {
  for (const fields of [
    { title: '', description: 'ok' },
    { title: '   \n\t', description: 'ok' },
    { title: null, description: 'ok' },
    { title: 'x'.repeat(101), description: 'ok' },
  ]) {
    assert.deepEqual(planCardCreate(fields), {
      ok: false,
      field: 'title',
      message: CARD_CREATE_VALIDATION_MESSAGE,
    })
  }

  assert.deepEqual(
    planCardCreate({ title: 'ok', description: 'y'.repeat(1001) }),
    {
      ok: false,
      field: 'description',
      message: CARD_CREATE_VALIDATION_MESSAGE,
    },
  )
})

test('deletion is admin-only and requires explicit confirmation', () => {
  assert.equal(canDeleteCards('admin'), true)
  for (const role of ['member', 'agent', 'owner', null, undefined]) {
    assert.equal(canDeleteCards(role), false)
  }

  const prompts = []
  assert.equal(
    confirmCardDelete((message) => {
      prompts.push(message)
      return true
    }),
    true,
  )
  assert.deepEqual(prompts, [CARD_DELETE_CONFIRMATION_MESSAGE])
  assert.equal(confirmCardDelete(() => false), false)
  assert.equal(confirmCardDelete(null), false)
})
