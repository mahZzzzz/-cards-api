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
  assignmentDisplay,
  formatCardDescription,
  formatCardStatus,
  getFocusableElements,
  isBackdropClick,
  isEscapeKey,
  nextFocusIndex,
} from '../src/board/cardDetails.ts'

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
