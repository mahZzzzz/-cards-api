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

    // -----------------------------------------------------------------------
    // E3: identity-based assignment helpers (mirror the Batch B API contract)
    // -----------------------------------------------------------------------

    // Accept a positive whole number from an input value or JSON number.
    // Anything else ("", "7x", 0, -3, 1.5, booleans, objects) is null.
    function parseAccountId(value) {
        if (typeof value === "number") {
            return Number.isInteger(value) && value > 0 ? value : null;
        }

        if (typeof value !== "string") {
            return null;
        }

        var text = value.trim();

        if (!/^\d+$/.test(text)) {
            return null;
        }

        var parsed = parseInt(text, 10);

        return parsed > 0 ? parsed : null;
    }

    // Decide the PATCH body for the Save Assignment action, using the
    // values PRE-FILLED when the modal opened as the baseline: a field the
    // user did not edit reflects stored state, not intent. Exactly one
    // representation can ever be sent (the server rejects both, and setting
    // one clears the other):
    //   - both fields edited     -> conflict (no request; server's own message)
    //   - id edited, invalid     -> invalid-id (no request, no guessing)
    //   - only id edited         -> { assignee_id: N }  (switch from legacy)
    //   - only name edited       -> { assignee: "text" } (switch to legacy,
    //                                or a plain rename)
    //   - name emptied via Save  -> noop: clearing uses Remove Assignment
    //   - nothing edited         -> noop
    function assignmentSavePlan(input) {
        var cfg = input || {};
        var rawText = typeof cfg.text === "string" ? cfg.text.trim() : "";
        var originalText =
            typeof cfg.originalText === "string" ? cfg.originalText.trim() : "";
        var rawId = cfg.accountIdRaw;
        var idEntered =
            rawId !== null && rawId !== undefined && String(rawId).trim() !== "";
        var parsedId = parseAccountId(rawId);
        var parsedOriginal = parseAccountId(cfg.originalAccountId);

        var textChanged = rawText !== originalText;
        var idChanged = (idEntered ? parsedId : null) !== parsedOriginal;

        if (idEntered && !parsedId) {
            // Junk in the id field counts as editing it, even when the
            // parsed value coincides with the stored one (e.g. "0").
            idChanged = true;
        }

        if (textChanged && idChanged) {
            return {
                mode: "conflict",
                payload: null,
                message:
                    "Cannot set both 'assignee' and 'assignee_id' - use one " +
                    "assignment form at a time.",
            };
        }

        if (idChanged) {
            if (!parsedId) {
                return {
                    mode: "invalid-id",
                    payload: null,
                    message: "Account ID must be a positive whole number.",
                };
            }

            return { mode: "identity", payload: { assignee_id: parsedId } };
        }

        if (textChanged) {
            if (!rawText) {
                return {
                    mode: "noop",
                    payload: null,
                    message:
                        "To clear the assignment, use Remove Assignment.",
                };
            }

            return { mode: "legacy", payload: { assignee: rawText } };
        }

        return {
            mode: "noop",
            payload: null,
            message: "Nothing to change - edit a name or an account ID.",
        };
    }

    // "Assign to me" may only use the id that /auth/me verified (E1 stored
    // sessions carry an id exclusively through applyMeIdentity, always a
    // JSON number). Any other value - including numeric strings - refuses
    // with a sign-in hint instead of assigning a guess.
    function assignToMePlan(verifiedId) {
        var id =
            typeof verifiedId === "number" &&
            Number.isInteger(verifiedId) &&
            verifiedId > 0
                ? verifiedId
                : null;

        if (!id) {
            return {
                mode: "unavailable",
                payload: null,
                message:
                    "Your verified account identity is unavailable. " +
                    "Please sign in again.",
            };
        }

        return { mode: "identity", payload: { assignee_id: id }, assigneeId: id };
    }

    // Remove Assignment clears only the ACTIVE representation, matching the
    // server rule that each explicit null clears its own field. Identity wins
    // on defensively-handled rows that somehow carry both.
    function assignmentClearPlan(card) {
        if (card && parseAccountId(card.assignee_id)) {
            return { mode: "identity", payload: { assignee_id: null } };
        }

        if (card && typeof card.assignee === "string" && card.assignee.length > 0) {
            return { mode: "legacy", payload: { assignee: null } };
        }

        return {
            mode: "noop",
            payload: null,
            message: "This card is already unassigned.",
        };
    }

    // Display text for the details modal. Identity rows show ONLY
    // "Account #N" (plus a viewer marker and a quoted legacy note on
    // inconsistent rows) - no username is invented anywhere, because no
    // user-directory endpoint exists. Legacy rows render the stored text
    // byte-for-byte; the caller must set it via textContent only.
    function assignmentDisplay(card, viewerId) {
        if (!card) {
            return "Unassigned";
        }

        var id = parseAccountId(card.assignee_id);

        if (id) {
            var parts = ["Account #" + id];

            if (typeof card.assignee === "string" && card.assignee.length > 0) {
                parts.push('(legacy text: "' + card.assignee + '")');
            }

            if (parseAccountId(viewerId) === id) {
                parts.push("(you)");
            }

            return parts.join(" ");
        }

        if (typeof card.assignee === "string" && card.assignee.length > 0) {
            return card.assignee;
        }

        return "Unassigned";
    }

    // -----------------------------------------------------------------------
    // E4: role-aware next-stage visibility (informs, never enforces)
    // -----------------------------------------------------------------------

    // Mirrors the server's ALLOWED_TRANSITIONS plus the Batch D agent
    // denials. The backend remains the single authority: whatever this
    // returns, a forbidden PATCH still answers 403 with the sanitized
    // server detail. No claim about card ownership/assignment is made -
    // that policy is unresolved.
    var NEXT_STAGE = {
        spec: "ready",
        ready: "in_progress",
        in_progress: "review",
        review: "done",
    };

    function nextStageAction(role, status) {
        if (status === "done") {
            // Existing terminal behavior preserved for every role: the
            // button stays and clicking yields the current explanation.
            return {
                visible: true,
                nextStatus: null,
                terminal: true,
                blocked: false,
                message: null,
            };
        }

        if (VALID_ROLES.indexOf(role) === -1) {
            // Unknown/absent role (should be impossible after E1 session
            // validation): show no action; the server decides everything.
            return {
                visible: false,
                nextStatus: null,
                terminal: false,
                blocked: true,
                message: null,
            };
        }

        var next = NEXT_STAGE[status];

        if (!next) {
            // Unrecognized status: mirror the old generic fallback so the
            // click still yields the existing "cannot move" explanation.
            return {
                visible: true,
                nextStatus: null,
                terminal: true,
                blocked: false,
                message: null,
            };
        }

        if (role === "agent" && (status === "spec" || status === "review")) {
            return {
                visible: false,
                nextStatus: next,
                terminal: false,
                blocked: true,
                message:
                    status === "spec"
                        ? "Agents cannot approve specs. A human must move this card to Ready."
                        : "Agents cannot move cards to Done. A human must validate and close this card.",
            };
        }

        return {
            visible: true,
            nextStatus: next,
            terminal: false,
            blocked: false,
            message: null,
        };
    }

    // -----------------------------------------------------------------------
    // B1.3: advisory duplicate hints for PRD preview drafts
    // -----------------------------------------------------------------------

    // Turn a draft's ``duplicate_matches`` into display rows, or null when
    // there is nothing to show (missing, non-array, empty, or entries without
    // a usable title). The backend flag is advisory only: callers render this
    // notice with textContent and never change selection/adding behaviour.
    // Every returned string is plain text safe for textContent, including
    // Persian titles passed through verbatim.
    function duplicateMatchesView(rawMatches) {
        if (!Array.isArray(rawMatches)) {
            return null;
        }

        var rows = [];

        for (var i = 0; i < rawMatches.length; i++) {
            var match = rawMatches[i];

            if (!match || typeof match !== "object") {
                continue;
            }

            var title =
                typeof match.title === "string" ? match.title.trim() : "";

            if (!title) {
                continue;
            }

            var similarity = match.similarity;
            var score =
                typeof similarity === "number" && Number.isFinite(similarity)
                    ? similarity.toFixed(2)
                    : null;

            rows.push({ title: title, score: score });
        }

        if (rows.length === 0) {
            return null;
        }

        return {
            message: "Possible duplicate — review before adding",
            matches: rows,
        };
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
        parseAccountId: parseAccountId,
        assignmentSavePlan: assignmentSavePlan,
        assignToMePlan: assignToMePlan,
        assignmentClearPlan: assignmentClearPlan,
        assignmentDisplay: assignmentDisplay,
        nextStageAction: nextStageAction,
        duplicateMatchesView: duplicateMatchesView,
    };
});
