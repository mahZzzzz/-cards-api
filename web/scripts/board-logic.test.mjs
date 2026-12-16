import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  BOARD_COLUMNS,
  groupCardsByStatus,
  sanitizeBoardError,
} from '../src/board/board.ts'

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
