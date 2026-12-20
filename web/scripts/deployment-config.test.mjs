import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const configPath = fileURLToPath(
  new URL('../deploy/nginx.cards-vue.conf.example', import.meta.url),
)
const openapiPath = fileURLToPath(
  new URL('../src/api/openapi.json', import.meta.url),
)
const config = readFileSync(configPath, 'utf8')
const openapi = JSON.parse(readFileSync(openapiPath, 'utf8'))

const PROXIED_PREFIXES = ['/auth', '/cards', '/prd', '/assistant']

test('example config stays a non-production placeholder using web/dist', () => {
  assert.match(config, /NOT deployed by this repository/)
  assert.match(config, /server_name cards\.example\.invalid;/)
  assert.match(config, /root \/opt\/cards\/web\/dist;/)
  assert.match(config, /client_max_body_size 12m;/)
})

test('every committed API path except the API root is covered by a proxy route', () => {
  assert.match(config, /location = \/health/)
  assert.match(
    config,
    /location ~ \^\/\(\?:auth\|cards\|prd\|assistant\)\(\?:\/\|\$\)/,
  )

  const apiPaths = Object.keys(openapi.paths)
  assert.ok(apiPaths.length > 0)

  for (const path of apiPaths) {
    if (path === '/') {
      continue
    }
    const covered =
      path === '/health' ||
      PROXIED_PREFIXES.some(
        (prefix) => path === prefix || path.startsWith(`${prefix}/`),
      )
    assert.ok(
      covered,
      `OpenAPI path ${path} needs an explicit proxy route and documentation update`,
    )
  }
})

test('proxy forwards original API paths and never routes GET / to FastAPI', () => {
  const proxyPassMatches = config.match(
    /proxy_pass http:\/\/cards_api_upstream;/g,
  )
  assert.equal(proxyPassMatches?.length, 2)
  assert.doesNotMatch(config, /proxy_pass http:\/\/cards_api_upstream\/;/)
  assert.match(config, /location \/ \{[\s\S]*?try_files \$uri \/index\.html;/)
  assert.doesNotMatch(config, /location = \/ \{\s*proxy_pass/)
})

test('static hosting provides SPA fallback and immutable hashed assets', () => {
  assert.match(config, /try_files \$uri \/index\.html;/)
  assert.match(
    config,
    /location \^~ \/assets\/ \{[\s\S]*?try_files \$uri =404;/,
  )
  assert.match(
    config,
    /location \^~ \/assets\/ \{[\s\S]*?Cache-Control "public, max-age=31536000, immutable"/,
  )
  assert.match(
    config,
    /location \/ \{[\s\S]*?Cache-Control "no-cache"/,
  )
})

test('example config sets HTTPS redirect, HSTS and strict static headers/CSP', () => {
  assert.match(config, /return 301 https:\/\/\$host\$request_uri;/)
  assert.match(config, /Strict-Transport-Security "max-age=31536000"/)
  assert.match(config, /X-Content-Type-Options "nosniff"/)
  assert.match(config, /X-Frame-Options "DENY"/)
  assert.match(config, /Referrer-Policy "no-referrer"/)

  const cspMatches = [
    ...config.matchAll(/Content-Security-Policy "([^"]+)"/g),
  ]
  assert.equal(cspMatches.length, 2)
  for (const [, policy] of cspMatches) {
    assert.match(policy, /default-src 'none'/)
    assert.match(policy, /script-src 'self'/)
    assert.match(policy, /style-src 'self'/)
    assert.match(policy, /connect-src 'self'/)
    assert.match(policy, /frame-ancestors 'none'/)
    assert.match(policy, /base-uri 'none'/)
    assert.doesNotMatch(policy, /unsafe-inline|unsafe-eval/)
  }
})
