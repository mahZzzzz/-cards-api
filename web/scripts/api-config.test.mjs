import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  API_BASE_URL_ENV_VAR,
  DEFAULT_PRODUCTION_API_BASE_URL,
  SAME_ORIGIN_API_BASE_URL,
  resolveApiBaseUrl,
} from '../src/config/apiBaseUrl.ts'

test('development default stays on the Vite same-origin proxy', () => {
  assert.equal(resolveApiBaseUrl(undefined, true), '')
  assert.equal(resolveApiBaseUrl('', true), '')
  assert.equal(resolveApiBaseUrl('   ', true), '')
})

test('production default is same-origin, not a browser localhost URL', () => {
  assert.equal(SAME_ORIGIN_API_BASE_URL, '')
  assert.equal(DEFAULT_PRODUCTION_API_BASE_URL, '')
  assert.equal(resolveApiBaseUrl(undefined, false), '')
  assert.equal(resolveApiBaseUrl('', false), '')
  assert.equal(resolveApiBaseUrl('   ', false), '')
  assert.doesNotMatch(DEFAULT_PRODUCTION_API_BASE_URL, /localhost|127\.0\.0\.1/)
})

test('root-relative same-origin paths normalize for both modes', () => {
  assert.equal(resolveApiBaseUrl('/', false), '')
  assert.equal(resolveApiBaseUrl(' / ', true), '')
  assert.equal(resolveApiBaseUrl('/api/', false), '/api')
  assert.equal(resolveApiBaseUrl(' /cards-api ', true), '/cards-api')
})

test('explicit production API base accepts only safe https origins', () => {
  assert.equal(
    resolveApiBaseUrl('https://api.example.test/', false),
    'https://api.example.test',
  )
  assert.equal(
    resolveApiBaseUrl('  https://api.example.test/cards-api/  ', false),
    'https://api.example.test/cards-api',
  )
})

test('development override may still use a local http API origin', () => {
  assert.equal(
    resolveApiBaseUrl('http://127.0.0.1:8000/', true),
    'http://127.0.0.1:8000',
  )
  assert.equal(
    resolveApiBaseUrl('http://localhost:9000', true),
    'http://localhost:9000',
  )
})

test('production rejects localhost, loopback, insecure and malformed API bases', () => {
  const unsafeProductionValues = [
    'http://127.0.0.1:8000',
    'http://localhost:8000',
    'https://localhost',
    'https://localhost./api',
    'https://app.localhost',
    'https://127.0.0.1:8443',
    'https://127.1',
    'https://0.0.0.0',
    'https://[::1]',
    'http://api.example.test',
    '//api.example.test',
    'api.example.test',
    'javascript:alert(1)',
    'https://user:secret@api.example.test',
    'https://api.example.test/?token=1',
    'https://api.example.test/#fragment',
    '/api?token=1',
    '/api#fragment',
    '/api\\evil',
  ]

  for (const value of unsafeProductionValues) {
    assert.throws(
      () => resolveApiBaseUrl(value, false),
      new RegExp(API_BASE_URL_ENV_VAR),
      `expected rejection for ${value}`,
    )
  }
})

test('invalid configuration errors do not echo embedded credentials', () => {
  assert.throws(
    () => resolveApiBaseUrl('https://user:super-secret@api.example.test', false),
    (error) => {
      assert.ok(error instanceof Error)
      assert.match(error.message, /VITE_CARDS_API_BASE_URL/)
      assert.doesNotMatch(error.message, /super-secret/)
      return true
    },
  )
})

test('development also rejects malformed configuration shapes', () => {
  for (const value of [
    '//api.example.test',
    'api.example.test',
    'ftp://api.example.test',
    'javascript:alert(1)',
    'https://user:pass@api.example.test',
    'https://api.example.test/?x=1',
    'https://api.example.test/#x',
  ]) {
    assert.throws(
      () => resolveApiBaseUrl(value, true),
      new RegExp(API_BASE_URL_ENV_VAR),
      `expected rejection for ${value}`,
    )
  }
})
