// Pure frontend identity/session helpers (Batch E1).
//
// Kept deliberately free of DOM and network access so they can be unit-tested
// with Node's built-in test runner (scripts/frontend-logic.test.mjs) without a
// browser, bundler, or new dependency. app.js attaches these to its session
// handling; the backend remains the authority on every rule mirrored here.
//
// The file works as a classic browser script (attaches a `CardsUi` global) and
// as a CommonJS module (sets `module.exports`) so Node can require it directly.
// It is intentionally NOT an ES module: the project adds no package.json/type
// markers or build tooling.

(function (globalScope, factory) {
    var api = factory();

    if (typeof module === "object" && module && module.exports) {
        module.exports = api;
    }

    if (globalScope) {
        globalScope.CardsUi = api;
    }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
    "use strict";

    // Mirror of the backend users.role CHECK ('admin','member','agent').
    var VALID_ROLES = ["admin", "member", "agent"];

    var MAX_DETAIL_LENGTH = 300;

    // eslint-disable-next-line no-control-regex
    var CONTROL_CHARS = /[\u0000-\u001F\u007F]/g;

    function isNonEmptyString(value) {
        return typeof value === "string" && value.length > 0;
    }

    function isPositiveInteger(value) {
        return typeof value === "number" && Number.isInteger(value) && value > 0;
    }

    function isValidRole(value) {
        return typeof value === "string" && VALID_ROLES.indexOf(value) !== -1;
    }

    // A valid stored/session object: string token, string username, allowed
    // role. A numeric id may be present; anything else about the id is ignored
    // here (normalizeSession decides whether to keep it).
    function sessionIsValid(session) {
        return Boolean(
            session &&
                typeof session === "object" &&
                isNonEmptyString(session.token) &&
                typeof session.username === "string" &&
                isValidRole(session.role)
        );
    }

    // Return a cleaned session object, or null when the stored value cannot be
    // trusted. A missing id is preserved as absent (legacy sessions stay
    // valid); a malformed id is dropped rather than invalidating the session,
    // so the caller simply hydrates it from /auth/me.
    function normalizeSession(raw) {
        if (!sessionIsValid(raw)) {
            return null;
        }

        var clean = {
            token: raw.token,
            username: raw.username,
            role: raw.role,
        };

        if (isPositiveInteger(raw.id)) {
            clean.id = raw.id;
        }

        return clean;
    }

    // /auth/me is fetched only for a valid session that is missing a usable
    // user id, keeping identity resolution server-authoritative.
    function meHydrationNeeded(session) {
        var clean = normalizeSession(session);

        return Boolean(clean) && !Object.prototype.hasOwnProperty.call(clean, "id");
    }

    // Merge an authoritative /auth/me response into the session. The server
    // values override local ones; the client token is never touched. Returns
    // null when either the session or the identity payload is malformed, so
    // callers can fall back to the unauthorized/login path instead of trusting
    // a partial identity.
    function applyMeIdentity(session, me) {
        var clean = normalizeSession(session);

        if (!clean) {
            return null;
        }

        if (
            !me ||
            typeof me !== "object" ||
            !isPositiveInteger(me.id) ||
            typeof me.username !== "string" ||
            !isValidRole(me.role)
        ) {
            return null;
        }

        return {
            token: clean.token,
            username: me.username,
            role: me.role,
            id: me.id,
        };
    }

    // Produce bounded, control-character-free display text from a server-
    // provided error detail (a plain string or a pydantic-style array of
    // { msg } objects). Missing, generic ("HTTP 403"), or empty details fall
    // back to the caller's message. This never fabricates content: the only
    // text it can show is what the API already returned, sanitized for
    // rendering (callers assign it via textContent/alert, never innerHTML).
    function sanitizeDetail(detail, fallback) {
        var message = "";

        if (typeof detail === "string") {
            message = detail;
        } else if (Array.isArray(detail)) {
            message = detail
                .map(function (item) {
                    if (item && typeof item === "object" && isNonEmptyString(item.msg)) {
                        return item.msg;
                    }

                    return safeStringify(item);
                })
                .filter(isNonEmptyString)
                .join("; ");
        } else if (typeof detail === "number" || typeof detail === "boolean") {
            message = String(detail);
        }

        message = String(message).replace(CONTROL_CHARS, "").trim();

        if (!message || /^HTTP\b/i.test(message)) {
            return fallback;
        }

        return message.slice(0, MAX_DETAIL_LENGTH);
    }

    function safeStringify(value) {
        try {
            return typeof value === "string" ? value : JSON.stringify(value);
        } catch (error) {
            return "";
        }
    }

    // E2: resolve the GET /cards request for the My Cards toggle. The
    // assignee id is taken ONLY from a normalized session, whose id is set
    // exclusively by applyMeIdentity from the server /auth/me response, so it
    // is never a manually entered or unverified cached value.
    //
    //   - toggle off                      -> the existing full-board call
    //   - toggle on, verified numeric id  -> GET /cards?assignee=<id>
    //   - toggle on, no verified id       -> "unavailable": callers MUST NOT
    //     fall back to the full board while claiming My Cards is active.
    function myCardsRequestPlan(session, enabled) {
        if (!enabled) {
            return { mode: "full", path: "/cards" };
        }

        var clean = normalizeSession(session);

        if (!clean || !isPositiveInteger(clean.id)) {
            return { mode: "unavailable", path: null };
        }

        return {
            mode: "mine",
            path: "/cards?assignee=" + encodeURIComponent(clean.id),
            assigneeId: clean.id,
        };
    }

    // E2: short, plain-text status line for the filtered board, safe for
    // textContent (no markup). Returns null when the full board is shown so
    // the caller hides the region. Invalid/missing counts fall into the
    // explicit empty state rather than printing NaN.
    function boardStatusMessage(plan, count) {
        if (!plan || plan.mode === "full") {
            return null;
        }

        if (plan.mode === "unavailable") {
            return "My Cards is unavailable because your account ID could " +
                "not be verified. Please sign in again.";
        }

        var effective = Number.isFinite(count) && count > 0 ? Math.trunc(count) : 0;

        if (effective === 0) {
            return "My Cards: no cards are assigned to account #" +
                plan.assigneeId + ".";
        }

        return "My Cards: showing " + effective +
            " assigned card(s) for account #" + plan.assigneeId + ".";
    }

    return {
        VALID_ROLES: VALID_ROLES,
        sessionIsValid: sessionIsValid,
        normalizeSession: normalizeSession,
        meHydrationNeeded: meHydrationNeeded,
        applyMeIdentity: applyMeIdentity,
        sanitizeDetail: sanitizeDetail,
        myCardsRequestPlan: myCardsRequestPlan,
        boardStatusMessage: boardStatusMessage,
    };
});
