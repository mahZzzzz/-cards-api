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

// ---------------------------------------------------------------------------
// E2: My Cards request planning — the filter id comes ONLY from the
// server-verified session identity (an id that exists solely after a
// successful /auth/me), never from manual input or unverified cache.
// ---------------------------------------------------------------------------

test("toggle off keeps the exact existing full-board request", () => {
    const plan = CardsUi.myCardsRequestPlan(validSession({ id: 3 }), false);

    assert.deepEqual(plan, { mode: "full", path: "/cards" });
});

test("toggle on uses the verified server id", () => {
    const plan = CardsUi.myCardsRequestPlan(validSession({ id: 7, role: "agent" }), true);

    assert.equal(plan.mode, "mine");
    assert.equal(plan.path, "/cards?assignee=7");
    assert.equal(plan.assigneeId, 7);
});

test("toggle on without a verified id is unavailable, never the full board", () => {
    for (const session of [
        validSession(), // legacy id-less session
        validSession({ id: "3" }), // string id is never trusted
        validSession({ id: 0 }),
        validSession({ id: -4 }),
        validSession({ id: 1.5 }),
        null,
        {},
        validSession({ role: "wizard" }),
    ]) {
        const plan = CardsUi.myCardsRequestPlan(session, true);

        assert.equal(
            plan.mode,
            "unavailable",
            `must refuse to filter for ${JSON.stringify(session)}`,
        );
        assert.equal(plan.path, null, "must not silently fall back to /cards");
    }
});

test("plan never embeds caller-controlled text in the path", () => {
    const hostile = validSession({ id: 5 });
    hostile.username = "x?assignee=999#frag";

    const plan = CardsUi.myCardsRequestPlan(hostile, true);

    assert.equal(plan.path, "/cards?assignee=5");
});

// ---------------------------------------------------------------------------
// E2: filter indication + empty state text (rendered via textContent only)
// ---------------------------------------------------------------------------

test("no status line for the unfiltered board", () => {
    assert.equal(
        CardsUi.boardStatusMessage({ mode: "full", path: "/cards" }, 3),
        null,
    );
});

test("filtered status reports the count and the verified account id", () => {
    const message = CardsUi.boardStatusMessage(
        { mode: "mine", path: "/cards?assignee=4", assigneeId: 4 },
        2
    );

    assert.match(message, /My Cards/);
    assert.match(message, /2/);
    assert.match(message, /#4/);
});

test("filtered empty state is explicit and distinct from an unfiltered board", () => {
    const message = CardsUi.boardStatusMessage(
        { mode: "mine", path: "/cards?assignee=4", assigneeId: 4 },
        0
    );

    assert.match(message, /no cards/i);
    assert.match(message, /#4/);

    // Missing/invalid counts must land in the empty-state branch, not NaN.
    const fallback = CardsUi.boardStatusMessage(
        { mode: "mine", path: "/cards?assignee=4", assigneeId: 4 },
        undefined
    );
    assert.equal(fallback, message);
});

test("unavailable identity tells the user to sign in again", () => {
    const message = CardsUi.boardStatusMessage({ mode: "unavailable", path: null }, 0);

    assert.match(message, /unavailable/i);
    assert.match(message, /sign in again/i);
});

test("status messages are plain text safe for textContent", () => {
    const messages = [
        CardsUi.boardStatusMessage({ mode: "mine", assigneeId: 4 }, 1),
        CardsUi.boardStatusMessage({ mode: "mine", assigneeId: 4 }, 0),
        CardsUi.boardStatusMessage({ mode: "unavailable", path: null }, 0),
    ];

    for (const message of messages) {
        assert.equal(typeof message, "string");
        assert.ok(!message.includes("<"), "no markup in status text");
        assert.ok(!message.includes(">"), "no markup in status text");
    }
});

// ---------------------------------------------------------------------------
// E3: identity-based assignment controls — payload planning mirrors the
// Batch B contract exactly: one representation per PATCH, backend switching
// semantics, sanitized clearing, and no invented usernames in display.
// ---------------------------------------------------------------------------

test("parseAccountId accepts only positive integers", () => {
    assert.equal(CardsUi.parseAccountId(7), 7);
    assert.equal(CardsUi.parseAccountId("7"), 7);
    assert.equal(CardsUi.parseAccountId("  42  "), 42);

    for (const bad of [null, undefined, "", "  ", "abc", 0, -3, 1.5, true, {}, "7x"]) {
        assert.equal(CardsUi.parseAccountId(bad), null, `must reject ${String(bad)}`);
    }
});

test("save plan with only an account id sends assignee_id alone", () => {
    const plan = CardsUi.assignmentSavePlan({ text: "", accountIdRaw: "7" });

    assert.equal(plan.mode, "identity");
    assert.deepEqual(plan.payload, { assignee_id: 7 });
});

test("save plan with only free text sends assignee alone (legacy path)", () => {
    const plan = CardsUi.assignmentSavePlan({ text: "  زهرا  ", accountIdRaw: "" });

    assert.equal(plan.mode, "legacy");
    assert.deepEqual(plan.payload, { assignee: "زهرا" });
});

test("save plan refuses both representations in one request", () => {
    const plan = CardsUi.assignmentSavePlan({ text: "someone", accountIdRaw: "4" });

    assert.equal(plan.mode, "conflict");
    assert.equal(plan.payload, null);
    assert.match(plan.message, /Cannot set both 'assignee' and 'assignee_id'/);
});

test("switching a legacy card to an id uses the untouched prefilled name", () => {
    // Details modal pre-fills both fields from the stored card. The user
    // typed ONLY the account id, so this is the documented backend switch
    // (set assignee_id -> legacy text cleared), not a conflict.
    const plan = CardsUi.assignmentSavePlan({
        text: "old name",
        accountIdRaw: "5",
        originalText: "old name",
        originalAccountId: null,
    });

    assert.equal(plan.mode, "identity");
    assert.deepEqual(plan.payload, { assignee_id: 5 });
});

test("typing a name on an id-linked card switches back to legacy", () => {
    const plan = CardsUi.assignmentSavePlan({
        text: "typed now",
        accountIdRaw: "4",
        originalText: "",
        originalAccountId: 4,
    });

    assert.equal(plan.mode, "legacy");
    assert.deepEqual(plan.payload, { assignee: "typed now" });
});

test("changing BOTH fields at once is the real conflict", () => {
    const plan = CardsUi.assignmentSavePlan({
        text: "fresh name",
        accountIdRaw: "9",
        originalText: "old name",
        originalAccountId: null,
    });

    assert.equal(plan.mode, "conflict");
    assert.equal(plan.payload, null);
});

test("saving without touching anything is a noop", () => {
    const plan = CardsUi.assignmentSavePlan({
        text: "same",
        accountIdRaw: "",
        originalText: "same",
        originalAccountId: null,
    });

    assert.equal(plan.mode, "noop");
    assert.equal(plan.payload, null);
});

test("clearing the name in the inputs does not unassign (Remove does)", () => {
    const plan = CardsUi.assignmentSavePlan({
        text: "",
        accountIdRaw: "",
        originalText: "had a name",
        originalAccountId: null,
    });

    assert.equal(plan.mode, "noop");
    assert.match(plan.message, /Remove Assignment/i);
});

test("save plan rejects a non-empty but invalid account id", () => {
    const plan = CardsUi.assignmentSavePlan({ text: "", accountIdRaw: "0" });

    assert.equal(plan.mode, "invalid-id");
    assert.equal(plan.payload, null);
    assert.match(plan.message, /positive whole number/i);
});

test("save plan with nothing entered is an explicit noop", () => {
    const plan = CardsUi.assignmentSavePlan({ text: "   ", accountIdRaw: "" });

    assert.equal(plan.mode, "noop");
    assert.equal(plan.payload, null);
    assert.ok(plan.message.length > 0);
});

test("every non-null save payload carries exactly one assignment key", () => {
    const cases = [
        { text: "ali", accountIdRaw: "" },
        { text: "", accountIdRaw: "9" },
    ];

    for (const input of cases) {
        const { payload } = CardsUi.assignmentSavePlan(input);
        const keys = Object.keys(payload);

        assert.equal(keys.length, 1);
        assert.ok(keys[0] === "assignee" || keys[0] === "assignee_id");
    }
});

test("assign-to-me uses only the server-verified id", () => {
    const plan = CardsUi.assignToMePlan(11);

    assert.equal(plan.mode, "identity");
    assert.deepEqual(plan.payload, { assignee_id: 11 });
});

test("assign-to-me refuses unverified identity", () => {
    for (const bad of [null, undefined, 0, "3", -1, {}]) {
        const plan = CardsUi.assignToMePlan(bad);

        assert.equal(plan.mode, "unavailable", `must refuse ${String(bad)}`);
        assert.equal(plan.payload, null);
        assert.match(plan.message, /sign in again/i);
    }
});

test("clear plan removes the active representation only", () => {
    assert.deepEqual(
        CardsUi.assignmentClearPlan({ assignee: null, assignee_id: 5 }).payload,
        { assignee_id: null }
    );
    assert.deepEqual(
        CardsUi.assignmentClearPlan({ assignee: "someone", assignee_id: null }).payload,
        { assignee: null }
    );
    // Identity takes precedence when a row somehow carries both.
    assert.deepEqual(
        CardsUi.assignmentClearPlan({ assignee: "text", assignee_id: 2 }).payload,
        { assignee_id: null }
    );
});

test("clear plan is a noop for an already unassigned card", () => {
    const plan = CardsUi.assignmentClearPlan({ assignee: null, assignee_id: null });

    assert.equal(plan.mode, "noop");
    assert.equal(plan.payload, null);
});

test("identity assignment displays as an account id, never an invented name", () => {
    const display = CardsUi.assignmentDisplay({ assignee: null, assignee_id: 7 }, 1);

    assert.equal(display, "Account #7");
});

test("identity assignment marks the viewer's own account", () => {
    const display = CardsUi.assignmentDisplay({ assignee: null, assignee_id: 7 }, 7);

    assert.equal(display, "Account #7 (you)");
});

test("legacy assignment displays the stored text exactly", () => {
    const stored = "  Ali.M  ";

    assert.equal(
        CardsUi.assignmentDisplay({ assignee: stored, assignee_id: null }, 3),
        stored
    );

    assert.equal(
        CardsUi.assignmentDisplay({ assignee: "زهرا", assignee_id: null }, null),
        "زهرا"
    );
});

test("unassigned and inconsistent rows are explicit", () => {
    assert.equal(
        CardsUi.assignmentDisplay({ assignee: null, assignee_id: null }, 3),
        "Unassigned"
    );

    const both = CardsUi.assignmentDisplay({ assignee: "old name", assignee_id: 4 }, null);
    assert.match(both, /Account #4/);
    assert.match(both, /old name/);
});

test("display output is plain text safe for textContent", () => {
    const display = CardsUi.assignmentDisplay({ assignee: "a<b>c", assignee_id: null }, null);

    assert.equal(display, "a<b>c");
    // The UI assigns this via textContent only (never innerHTML), asserted by
    // the app wiring; the helper itself must not add markup of its own.
    assert.ok(!display.includes("script"));
});

// ---------------------------------------------------------------------------
// E4: role-aware next-stage decisions. This mirrors — and NEVER replaces —
// the Batch D server rules: agents are denied spec -> ready (approval) and
// review -> done (completion); every human move and the terminal done state
// stay exactly as before. No ownership/assigned-card claim may appear.
// ---------------------------------------------------------------------------

const ALL_STATUSES = ["spec", "ready", "in_progress", "review", "done"];

test("member and admin keep every valid next-stage move", () => {
    for (const role of ["member", "admin"]) {
        const expected = {
            spec: "ready",
            ready: "in_progress",
            in_progress: "review",
            review: "done",
        };

        for (const [status, next] of Object.entries(expected)) {
            const decision = CardsUi.nextStageAction(role, status);

            assert.equal(decision.visible, true, `${role}/${status}`);
            assert.equal(decision.blocked, false, `${role}/${status}`);
            assert.equal(decision.nextStatus, next, `${role}/${status}`);
            assert.equal(decision.terminal, false, `${role}/${status}`);
        }
    }
});

test("agent keeps the doing-work moves", () => {
    const started = CardsUi.nextStageAction("agent", "ready");
    assert.equal(started.visible, true);
    assert.equal(started.blocked, false);
    assert.equal(started.nextStatus, "in_progress");

    const submitted = CardsUi.nextStageAction("agent", "in_progress");
    assert.equal(submitted.visible, true);
    assert.equal(submitted.blocked, false);
    assert.equal(submitted.nextStatus, "review");
});

test("agent approval move is hidden and blocked", () => {
    const decision = CardsUi.nextStageAction("agent", "spec");

    assert.equal(decision.visible, false);
    assert.equal(decision.blocked, true);
    assert.equal(decision.nextStatus, "ready");
    assert.match(decision.message, /human|cannot/i);
});

test("agent completion move is hidden and blocked", () => {
    const decision = CardsUi.nextStageAction("agent", "review");

    assert.equal(decision.visible, false);
    assert.equal(decision.blocked, true);
    assert.equal(decision.nextStatus, "done");
    assert.match(decision.message, /human|cannot/i);
});

test("terminal done behavior is preserved for every role", () => {
    for (const role of ["admin", "member", "agent"]) {
        const decision = CardsUi.nextStageAction(role, "done");

        assert.equal(decision.visible, true, role);
        assert.equal(decision.terminal, true, role);
        assert.equal(decision.blocked, false, role);
        assert.equal(decision.nextStatus, null, role);
    }
});

test("unknown status falls back to the existing terminal-style behavior", () => {
    const decision = CardsUi.nextStageAction("member", "archived");

    assert.equal(decision.visible, true);
    assert.equal(decision.terminal, true);
    assert.equal(decision.nextStatus, null);
});

test("unrecognized or missing role shows no stage action", () => {
    for (const role of [null, undefined, "wizard", "root"]) {
        const decision = CardsUi.nextStageAction(role, "ready");

        assert.equal(decision.visible, false, String(role));
        assert.equal(decision.blocked, true, String(role));
        assert.equal(decision.nextStatus, null, String(role));
    }
});

test("no message may claim cards are restricted by assignment", () => {
    // Requirement 7: the ownership/assigned-card policy is UNRESOLVED;
    // the UI must never imply it exists.
    for (const role of ["agent", "member", "admin"]) {
        for (const status of ALL_STATUSES) {
            const { message } = CardsUi.nextStageAction(role, status);

            if (message) {
                assert.doesNotMatch(
                    message,
                    /assign|own card|assigned to (you|the agent)/i,
                    `${role}/${status}: ${message}`
                );
            }
        }
    }
});

test("stage-decision messages are markup-free", () => {
    for (const role of ["agent", "member", "admin", null]) {
        for (const status of [...ALL_STATUSES, "bogus"]) {
            const { message } = CardsUi.nextStageAction(role, status);

            if (message) {
                assert.ok(!message.includes("<"), `${role}/${status}`);
                assert.ok(!message.includes(">"), `${role}/${status}`);
            }
        }
    }
});

test("matrix invariant: blocked never coincides with a suggested next status while visible", () => {
    for (const role of ["agent", "member", "admin"]) {
        for (const status of ALL_STATUSES) {
            const decision = CardsUi.nextStageAction(role, status);

            if (decision.visible && !decision.terminal) {
                assert.equal(decision.blocked, false);
                assert.ok(decision.nextStatus);
            }
        }
    }
});

test("save plan messages are markup-free", () => {
    const plans = [
        CardsUi.assignmentSavePlan({ text: "x", accountIdRaw: "1" }),
        CardsUi.assignmentSavePlan({ text: "", accountIdRaw: "0" }),
        CardsUi.assignmentSavePlan({ text: "", accountIdRaw: "" }),
        CardsUi.assignToMePlan(null),
    ];

    for (const plan of plans) {
        if (plan.message) {
            assert.ok(!plan.message.includes("<"), plan.message);
            assert.ok(!plan.message.includes(">"), plan.message);
        }
    }
});

// ---------------------------------------------------------------------------
// B1.3: PRD preview duplicate hints. The backend flag is advisory only; the
// helper produces plain-text rows for textContent rendering and never decides
// selection or adding.
// ---------------------------------------------------------------------------

test("duplicate matches produce a review notice with title and score", () => {
    const view = CardsUi.duplicateMatchesView([
        {
            id: 7,
            title: "Existing login screen",
            similarity: 0.87,
        },
    ]);

    assert.equal(
        view.message,
        "Possible duplicate — review before adding",
    );
    assert.deepEqual(view.matches, [
        { title: "Existing login screen", score: "0.87" },
    ]);
});

test("duplicate scores are formatted to two decimals and keep order", () => {
    const view = CardsUi.duplicateMatchesView([
        { id: 1, title: "First card", similarity: 0.9 },
        { id: 2, title: "Second card", similarity: 1 },
    ]);

    assert.deepEqual(view.matches, [
        { title: "First card", score: "0.90" },
        { title: "Second card", score: "1.00" },
    ]);
});

test("duplicate Persian titles pass through verbatim", () => {
    const view = CardsUi.duplicateMatchesView([
        {
            id: 2102,
            title: "پیاده‌سازی کامنت برای کارت‌ها",
            similarity: 0.89,
        },
    ]);

    assert.equal(view.matches[0].title, "پیاده‌سازی کامنت برای کارت‌ها");
    assert.equal(view.matches[0].score, "0.89");
});

test("empty or missing duplicate matches render nothing", () => {
    for (const value of [undefined, null, [], "matches", {}, 0]) {
        assert.equal(
            CardsUi.duplicateMatchesView(value),
            null,
            `must hide for ${JSON.stringify(value)}`,
        );
    }
});

test("unusable entries are skipped and an invalid score is omitted", () => {
    const view = CardsUi.duplicateMatchesView([
        null,
        "not-an-object",
        { id: 1, similarity: 0.9 },
        { id: 2, title: "   ", similarity: 0.9 },
        { id: 3, title: "Kept card", similarity: "0.87" },
    ]);

    assert.deepEqual(view.matches, [
        { title: "Kept card", score: null },
    ]);
});

test("duplicate notice strings are plain text, never markup", () => {
    const hostile = "<img src=x onerror=alert(1)>";
    const view = CardsUi.duplicateMatchesView([
        { id: 1, title: hostile, similarity: 0.91 },
    ]);

    assert.equal(view.matches[0].title, hostile);
    assert.ok(!view.message.includes("<"));
    assert.ok(!view.message.includes(">"));
});

test("duplicateMatchesView does not mutate its input", () => {
    const matches = [
        { id: 1, title: "  Existing card  ", similarity: 0.87 },
    ];
    const snapshot = JSON.stringify(matches);

    CardsUi.duplicateMatchesView(matches);

    assert.equal(JSON.stringify(matches), snapshot);
});
