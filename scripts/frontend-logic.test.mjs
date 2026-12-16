// Batch E1: node:test coverage for the pure frontend identity helpers.
//
// Run with:  node --test scripts/frontend-logic.test.mjs
//
// Scope: session validation for the three account roles, /auth/me hydration
// decisions, server-authoritative identity merging, and sanitized 403-detail
// display. My Cards filtering (E2), assignment payloads (E3) and agent
// action visibility (E4) are intentionally NOT covered or implemented here.

import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

// ui-logic.js is a plain classic-browser script (no build tooling, no ESM
// package markers). Node loads it through its CommonJS interop: the module
// exports itself when `module` exists and attaches to the global object in
// the browser.
const require = createRequire(import.meta.url);
const CardsUi = require("../frontend/ui-logic.js");

const validSession = (extra = {}) => ({
    token: "opaque-token-value",
    username: "someone",
    role: "member",
    ...extra,
});

// ---------------------------------------------------------------------------
// sessionIsValid / normalizeSession — three accepted roles, nothing else
// ---------------------------------------------------------------------------

test("accepts admin, member and agent sessions", () => {
    for (const role of ["admin", "member", "agent"]) {
        assert.equal(
            CardsUi.normalizeSession(validSession({ role })) !== null,
            true,
            `role ${role} must be a valid frontend session`,
        );
    }
});

test("rejects unknown roles and malformed sessions", () => {
    assert.equal(CardsUi.normalizeSession(validSession({ role: "wizard" })), null);
    assert.equal(CardsUi.normalizeSession(validSession({ role: 1 })), null);
    assert.equal(CardsUi.normalizeSession(validSession({ token: "" })), null);
    assert.equal(CardsUi.normalizeSession(validSession({ token: 42 })), null);
    assert.equal(CardsUi.normalizeSession({ username: "x", role: "member" }), null);
    assert.equal(CardsUi.normalizeSession(null), null);
    assert.equal(CardsUi.normalizeSession(undefined), null);
    assert.equal(CardsUi.normalizeSession("session"), null);
    assert.equal(CardsUi.normalizeSession({}), null);
});

test("preserves legacy sessions without an id", () => {
    const legacy = validSession();
    const normalized = CardsUi.normalizeSession(legacy);

    assert.equal(normalized.username, "someone");
    assert.equal(normalized.role, "member");
    assert.equal("id" in normalized, false);
});

test("drops invalid stored ids but keeps the session usable", () => {
    for (const bad of ["3", 0, -1, 1.5, {}, null, undefined]) {
        const normalized = CardsUi.normalizeSession(validSession({ id: bad }));

        assert.notEqual(normalized, null);
        assert.equal("id" in normalized, false, `id ${String(bad)} must be dropped`);
    }
});

test("keeps a valid positive integer id", () => {
    const normalized = CardsUi.normalizeSession(validSession({ id: 7 }));

    assert.equal(normalized.id, 7);
});

// ---------------------------------------------------------------------------
// meHydrationNeeded — /auth/me is fetched only when needed
// ---------------------------------------------------------------------------

test("hydration is needed for valid sessions without an id", () => {
    assert.equal(CardsUi.meHydrationNeeded(validSession()), true);
    assert.equal(CardsUi.meHydrationNeeded(validSession({ id: 2 })), false);
});

test("no hydration for invalid or missing sessions", () => {
    assert.equal(CardsUi.meHydrationNeeded(null), false);
    assert.equal(CardsUi.meHydrationNeeded({}), false);
    assert.equal(CardsUi.meHydrationNeeded(validSession({ role: "wizard" })), false);
});

// ---------------------------------------------------------------------------
// applyMeIdentity — the server response is authoritative
// ---------------------------------------------------------------------------

test("server identity overrides stale local values", () => {
    const stored = validSession({
        role: "member",
        username: "old-name",
        id: 99,
    });
    const me = { id: 3, username: "renamed", role: "agent" };

    const updated = CardsUi.applyMeIdentity(stored, me);

    assert.equal(updated.id, 3);
    assert.equal(updated.username, "renamed");
    assert.equal(updated.role, "agent");
    // The token is never replaced by the identity response.
    assert.equal(updated.token, stored.token);
});

test("malformed identity responses are rejected", () => {
    const stored = validSession();

    for (const bad of [
        null,
        undefined,
        {},
        { id: 1, username: "x", role: "wizard" },
        { id: 0, username: "x", role: "member" },
        { id: "1", username: "x", role: "member" },
        { id: 1, role: "member" },
        { id: 1, username: 5, role: "member" },
        "me",
    ]) {
        assert.equal(
            CardsUi.applyMeIdentity(stored, bad),
            null,
            `must reject ${JSON.stringify(bad)}`,
        );
    }
});

test("applyMeIdentity never mutates its inputs", () => {
    const stored = validSession();
    const me = { id: 4, username: "runner-1", role: "agent" };
    const storedSnapshot = JSON.stringify(stored);
    const meSnapshot = JSON.stringify(me);

    CardsUi.applyMeIdentity(stored, me);

    assert.equal(JSON.stringify(stored), storedSnapshot);
    assert.equal(JSON.stringify(me), meSnapshot);
});

// ---------------------------------------------------------------------------
// sanitizeDetail — safe display of server-provided 403 details
// ---------------------------------------------------------------------------

test("passes clean sanitized details through", () => {
    const detail = "Agents cannot approve specs or move cards to done";

    assert.equal(CardsUi.sanitizeDetail(detail, "fallback"), detail);
});

test("joins pydantic-style detail arrays", () => {
    const detail = [
        { msg: "Input should be greater than or equal to 1" },
        { msg: "Second problem" },
    ];

    assert.equal(
        CardsUi.sanitizeDetail(detail, "fallback"),
        "Input should be greater than or equal to 1; Second problem",
    );
});

test("falls back for missing, generic or empty details", () => {
    for (const bad of [undefined, null, "", "   ", "HTTP 403"]) {
        assert.equal(CardsUi.sanitizeDetail(bad, "Permission denied."), "Permission denied.");
    }
});

test("strips control characters and bounds length", () => {
    const sneaky = "ok\u0000\u001b[31mmessage";
    assert.equal(CardsUi.sanitizeDetail(sneaky, "x"), "ok[31mmessage");

    const huge = "a".repeat(5000);
    const capped = CardsUi.sanitizeDetail(huge, "x");
    assert.ok(capped.length <= 300, "display text must stay bounded");
});

test("non-string scalars are coerced, objects are refused", () => {
    assert.equal(CardsUi.sanitizeDetail(42, "fallback"), "42");
    assert.equal(CardsUi.sanitizeDetail({ detail: "nested" }, "fallback"), "fallback");
});
