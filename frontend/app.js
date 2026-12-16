
const API_URL = "http://127.0.0.1:8000";

const SESSION_KEY = "cardsBoardSession";

const loginScreen = document.getElementById("login-screen");
const loginForm = document.getElementById("login-form");
const loginError = document.getElementById("login-error");
const loginSubmitButton = document.getElementById("login-submit-btn");
const loginUsernameInput = document.getElementById("login-username");
const loginPasswordInput = document.getElementById("login-password");
const appHeader = document.getElementById("app-header");
const appMain = document.getElementById("app-main");
const sessionUser = document.getElementById("session-user");
const logoutButton = document.getElementById("logout-btn");

// E2: My Cards toggle state. In-memory only (never persisted), OFF by
// default, and reset whenever a different identity signs in or the user
// logs out. The checkbox + status region live in index.html.
const myCardsToggle = document.getElementById("my-cards-toggle");
const boardFilterStatus = document.getElementById("board-filter-status");
let myCardsEnabled = false;
let boardFilterError = "";

function resetMyCards() {
    myCardsEnabled = false;
    boardFilterError = "";

    if (myCardsToggle) {
        myCardsToggle.checked = false;
    }

    if (boardFilterStatus) {
        boardFilterStatus.textContent = "";
        boardFilterStatus.hidden = true;
    }
}

function updateBoardFilterStatus(plan, count) {
    if (!boardFilterStatus) {
        return;
    }

    // A one-shot error (e.g. identity lost while toggling) wins over the
    // normal status line for exactly one render, then clears.
    const message = boardFilterError || CardsUi.boardStatusMessage(plan, count);
    boardFilterError = "";

    if (message) {
        boardFilterStatus.textContent = message;
        boardFilterStatus.hidden = false;
    } else {
        boardFilterStatus.textContent = "";
        boardFilterStatus.hidden = true;
    }
}

function readSession() {
    try {
        const raw = sessionStorage.getItem(SESSION_KEY);

        if (!raw) {
            return null;
        }

        // Batch E1: validation now lives in the tested pure helper. The
        // agent role is accepted alongside admin/member, sessions stored
        // before the numeric id existed stay valid, and a malformed stored
        // id is dropped instead of logging the user out (it is re-hydrated
        // from /auth/me).
        return CardsUi.normalizeSession(JSON.parse(raw));

    } catch (_) {
        return null;
    }
}

function saveSession(session) {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify(session));
}

function clearSession() {
    sessionStorage.removeItem(SESSION_KEY);
}

function showLogin(message = "") {
    appHeader.hidden = true;
    appMain.hidden = true;
    loginScreen.hidden = false;
    sessionUser.textContent = "";
    loginPasswordInput.value = "";

    document.querySelectorAll(".modal").forEach(modal => {
        modal.hidden = true;
    });

    if (message) {
        loginError.textContent = message;
        loginError.hidden = false;
    } else {
        loginError.textContent = "";
        loginError.hidden = true;
    }

    loginUsernameInput.focus();
}

function showApp(session) {
    loginScreen.hidden = true;
    loginError.hidden = true;
    appHeader.hidden = false;
    appMain.hidden = false;
    sessionUser.textContent = `${session.username} (${session.role})`;

    // Members may view and edit cards, but only admins may delete them.
    // The backend enforces this; this only keeps the UI consistent.
    deleteCardButton.hidden = session.role !== "admin";
}

function handleUnauthorized() {
    clearSession();
    showLogin("Your session expired. Please sign in again.");
}

function handleApiError(error, fallbackMessage) {
    if (error && error.status === 401) {
        return;
    }

    if (error && error.status === 403) {
        alert(error.message);
        return;
    }

    alert(fallbackMessage);
}

async function apiFetch(path, options = {}) {
    const session = readSession();
    const headers = new Headers(options.headers || {});

    if (session) {
        headers.set("Authorization", `Bearer ${session.token}`);
    }

    const response = await fetch(`${API_URL}${path}`, {
        ...options,
        headers
    });

    if (response.status === 401) {
        handleUnauthorized();
        const error = new Error(
            "Your session expired. Please sign in again."
        );
        error.status = 401;
        throw error;
    }

    if (response.status === 403) {
        // Batch E1: show the server's sanitized denial reason when it
        // provides one (for example "Agents cannot approve specs or move
        // cards to done", "Admin privileges required"), falling back to the
        // old generic message for any generic/empty body. The text is
        // control-character-stripped and length-bounded by the tested
        // helper, and callers surface it only via alert/textContent, so no
        // markup is ever interpreted. The backend still enforces every
        // rule; this only reports its decision truthfully.
        const detail = await readApiError(response);

        const error = new Error(
            CardsUi.sanitizeDetail(
                detail,
                "You do not have permission to perform this action."
            )
        );
        error.status = 403;
        throw error;
    }

    return response;
}


// Batch E1: the server session is the single source of truth for who the
// caller is. /auth/me is fetched after a fresh login and whenever a stored
// session predates the numeric id; the merged identity replaces any stale
// local username/role, the token is never replaced, and a non-401 failure
// simply leaves the stored session intact for a retry on next startup.
// A 401 routes through apiFetch's existing unauthorized flow and aborts.
async function hydrateIdentity(session) {
    if (!CardsUi.meHydrationNeeded(session)) {
        return session;
    }

    try {
        const response = await apiFetch("/auth/me");

        if (!response.ok) {
            return session;
        }

        const updated = CardsUi.applyMeIdentity(session, await response.json());

        if (updated) {
            saveSession(updated);
            showApp(updated);
            return updated;
        }

        return session;

    } catch (error) {
        if (error && error.status === 401) {
            return null;
        }

        return session;
    }
}

// Get cards from the FastAPI backend
async function loadCards() {
    // E2: one central, filter-aware refresh. Every existing flow (create,
    // edit, comment, delete, PRD, assistant, next-stage) calls loadCards()
    // unchanged and automatically keeps honoring the current My Cards state.
    const plan = CardsUi.myCardsRequestPlan(readSession(), myCardsEnabled);

    // Requirement 9: if My Cards is claimed active but the verified identity
    // is unavailable, never show the full board AS IF it were filtered. The
    // toggle is reverted (it no longer claims My Cards), an explicit error is
    // surfaced once, and the honest unfiltered board is refreshed underneath.
    if (plan.mode === "unavailable") {
        myCardsEnabled = false;

        if (myCardsToggle) {
            myCardsToggle.checked = false;
        }

        boardFilterError = CardsUi.boardStatusMessage(
            { mode: "unavailable" },
            0
        );

        return loadCards();
    }

    try {
        const response = await apiFetch(plan.path);

        if (!response.ok) {
            throw new Error(`HTTP error: ${response.status}`);
        }

        const cards = await response.json();

        // Clear all columns before displaying cards
        document.querySelectorAll(".card-list").forEach(list => {
            list.innerHTML = "";
        });

        // Display each card in its corresponding column
        cards.forEach(card => {
            const column = document.querySelector(
                `#${card.status} .card-list`
            );

            if (!column) return;

            const cardElement = document.createElement("div");
            cardElement.className = "card";

            const title = document.createElement("h3");
            title.dir = "auto";
            title.textContent = card.title;

            const description = document.createElement("p");
            description.dir = "auto";
            description.textContent = card.description || "";

            cardElement.appendChild(title);
            cardElement.appendChild(description);

            cardElement.style.cursor = "pointer";

            cardElement.addEventListener("click", () => {   
                showCardDetails(card.id);
            });

            column.appendChild(cardElement);
        });

        updateBoardFilterStatus(plan, cards.length);

    } catch (error) {
        console.error("Failed to load cards:", error);
        handleApiError(error, "Could not connect to the Cards API.");
    }
}

async function setMyCards(enabled) {
    myCardsEnabled = Boolean(enabled);

    // Only fetch the verified identity lazily when My Cards is turned on and
    // the stored session still lacks a server-derived id.
    if (myCardsEnabled) {
        let session = readSession();

        if (session && CardsUi.meHydrationNeeded(session)) {
            session = await hydrateIdentity(session);

            if (!session) {
                // 401 during hydration: apiFetch already routed to login.
                myCardsEnabled = false;

                if (myCardsToggle) {
                    myCardsToggle.checked = false;
                }
            }
        }
    }

    await loadCards();
}

if (myCardsToggle) {
    myCardsToggle.addEventListener("change", () => {
        setMyCards(myCardsToggle.checked);
    });
}

// Cards are loaded after authentication succeeds (see startApp).


const cardModal = document.getElementById("card-modal");
const cardForm = document.getElementById("card-form");
const addCardButton = document.getElementById("add-card-btn");
const cancelCardButton = document.getElementById("cancel-card-btn");

// Open the Add Card form
addCardButton.addEventListener("click", () => {
    cardModal.hidden = false;
    document.getElementById("card-title").focus();
});

// Close the form without creating a card
cancelCardButton.addEventListener("click", () => {
    cardModal.hidden = true;
    cardForm.reset();
});

// Create a new card
cardForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const title = document.getElementById("card-title").value.trim();
    const description = document.getElementById("card-description").value.trim();

    if (!title || title.length > 100 || description.length > 1000) {
        alert("Please check the title and description lengths.");
        return;
    }

    try {
        const response = await apiFetch("/cards", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                title: title,
                description: description
            })
        });

        if (!response.ok) {
            throw new Error(`HTTP error: ${response.status}`);
        }

        cardModal.hidden = true;
        cardForm.reset();

        await loadCards();

    } catch (error) {
        console.error("Failed to create card:", error);
        handleApiError(error, "Could not create the card.");
    }
});



const detailsModal = document.getElementById("details-modal");
const closeDetailsButton = document.getElementById("close-details-btn");

// E3: identity-based assignment controls.
const assigneeInput = document.getElementById("assignee-input");
const assigneeIdInput = document.getElementById("assignee-id-input");
const saveAssigneeButton = document.getElementById("save-assignee-btn");
const assignMeButton = document.getElementById("assign-me-btn");
const removeAssigneeButton = document.getElementById("remove-assignee-btn");
const assignmentError = document.getElementById("assignment-error");
let detailsCard = null;

// Load and display one card's details
async function showCardDetails(cardId) {
    try {
        const response = await apiFetch(`/cards/${cardId}`);

        if (!response.ok) {
            throw new Error(`HTTP error: ${response.status}`);
        }

        const card = await response.json();
        detailsModal.dataset.cardId = card.id;
        detailsCard = card;

        document.getElementById("detail-id").textContent = card.id;

        const detailTitle = document.getElementById("detail-title");
        detailTitle.dir = "auto";
        detailTitle.textContent = card.title;

        const detailDescription = document.getElementById("detail-description");
        detailDescription.dir = "auto";
        detailDescription.textContent = card.description || "No description";
        document.getElementById("detail-status").textContent =
            card.status.replaceAll("_", " ");

        // E4: reflect the server-side Batch D agent rules in this modal.
        // Visibility is information only - the backend stays authoritative,
        // and any forbidden request still renders the sanitized 403 detail.
        const viewerRole = (readSession() || {}).role;
        const stageDecision = CardsUi.nextStageAction(viewerRole, card.status);

        nextStageButton.hidden = !stageDecision.visible;

        if (stageDecision.message) {
            nextStageButton.title = stageDecision.message;
        } else {
            nextStageButton.removeAttribute("title");
        }

        // E3: identity-linked rows show as "Account #N" (never an invented
        // name); legacy rows show the stored free text exactly. The verified
        // viewer id (only ever from /auth/me) adds a "(you)" marker.
        const verifiedId = (readSession() || {}).id;

        document.getElementById("detail-assignee").textContent =
            CardsUi.assignmentDisplay(card, verifiedId);

        // Reflect each representation independently so a stale field cannot
        // be submitted alongside the active one.
        assigneeInput.value = card.assignee || "";
        assigneeIdInput.value =
            card.assignee_id === null || card.assignee_id === undefined
                ? ""
                : String(card.assignee_id);

        clearAssignmentError();

        await loadComments(card.id);
        detailsModal.hidden = false;

    } catch (error) {
        console.error("Failed to load card details:", error);
        handleApiError(error, "Could not load card details.");
    }
}


// E3: assignment PATCH plumbing shared by Save / Assign to me / Remove.
// The tested CardsUi planners decide the single-representation payload;
// this layer only executes the request, surfaces the backend's sanitized
// validation error inline (without mutating the card UI on failure), and
// refreshes through the E2 filter-aware loadCards() on success.
function showAssignmentError(message) {
    if (assignmentError) {
        assignmentError.textContent = message;
        assignmentError.hidden = false;
    }
}

function clearAssignmentError() {
    if (assignmentError) {
        assignmentError.textContent = "";
        assignmentError.hidden = true;
    }
}

async function applyAssignmentPatch(cardId, payload) {
    const response = await apiFetch(`/cards/${cardId}`, {
        method: "PATCH",
        headers: {
            "Content-Type": "application/json"
        },
        body: JSON.stringify(payload)
    });

    if (!response.ok) {
        // 422 (unknown account id, validation) or any other non-OK: read
        // the server's sanitized detail instead of a bare status string,
        // so the user learns exactly what was rejected. Nothing local was
        // changed; the caller keeps the modal inputs as they were.
        const detail = await readApiError(response);

        const error = new Error(
            CardsUi.sanitizeDetail(detail, "The assignment was not saved.")
        );
        error.status = response.status;
        throw error;
    }

    return response.json();
}

async function runAssignmentPlan(plan) {
    if (!plan.payload) {
        // conflict / invalid-id / noop / unavailable: explicit local
        // feedback, no request, no card mutation.
        showAssignmentError(plan.message);
        return;
    }

    const cardId = detailsModal.dataset.cardId;

    try {
        await applyAssignmentPatch(cardId, plan.payload);
        clearAssignmentError();
        await showCardDetails(cardId);
        await loadCards();

    } catch (error) {
        console.error("Failed to update assignment:", error);

        if (error.status === 401) {
            // apiFetch already routed the expired session to the login
            // screen; adding an inline message is pointless there.
            return;
        }

        // 403/404/409/422 and network failures: inline, sanitized, and the
        // board/modal state is deliberately left untouched (requirement 12).
        showAssignmentError(error.message);
    }
}

saveAssigneeButton.addEventListener("click", () => {
    runAssignmentPlan(
        CardsUi.assignmentSavePlan({
            text: assigneeInput.value,
            accountIdRaw: assigneeIdInput.value,
            // E3: baseline = values pre-filled when the modal opened, so a
            // stored legacy name never blocks switching to an account id
            // (and vice versa) unless the user edited both fields.
            originalText: detailsCard ? detailsCard.assignee || "" : "",
            originalAccountId: detailsCard ? detailsCard.assignee_id : null,
        })
    );
});

assignMeButton.addEventListener("click", async () => {
    // The id may only come from the /auth/me-verified session (E1/E2 rule).
    let session = readSession();

    if (session && CardsUi.meHydrationNeeded(session)) {
        session = await hydrateIdentity(session);
    }

    runAssignmentPlan(
        CardsUi.assignToMePlan(session ? session.id : null)
    );
});

removeAssigneeButton.addEventListener("click", () => {
    runAssignmentPlan(CardsUi.assignmentClearPlan(detailsCard));
});


// Close details window
closeDetailsButton.addEventListener("click", () => {
    detailsModal.hidden = true;
    detailsCard = null;
});


const nextStageButton = document.getElementById("next-stage-btn");

nextStageButton.addEventListener("click", async () => {
    const cardId = detailsModal.dataset.cardId;

    if (!cardId) return;

    // E4: prefer the card object loaded when the modal opened; fall back to
    // the rendered text only if it is somehow unavailable.
    const currentStatus = detailsCard
        ? detailsCard.status
        : document
            .getElementById("detail-status")
            .textContent
            .replaceAll(" ", "_");

    const session = readSession();
    const decision = CardsUi.nextStageAction(
        session ? session.role : null,
        currentStatus
    );

    if (decision.terminal) {
        alert("This card cannot move to another stage.");
        return;
    }

    if (decision.blocked || !decision.visible) {
        // Defense in depth: hiding the button is information, never the
        // control. If a stale state ever reaches a send anyway, the server
        // still answers 403 and apiFetch surfaces the sanitized detail.
        alert(
            decision.message ||
                "You cannot move this card to the next stage."
        );
        return;
    }

    const nextStatus = decision.nextStatus;

    try {
        const response = await apiFetch(`/cards/${cardId}`, {
            method: "PATCH",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                status: nextStatus
            })
        });

        if (!response.ok) {
            throw new Error(`HTTP error: ${response.status}`);
        }

        detailsModal.hidden = true;
        detailsCard = null;
        await loadCards();

    } catch (error) {
        console.error("Failed to update card status:", error);
        handleApiError(error, "Could not move the card to the next stage.");
    }
});


const deleteCardButton = document.getElementById("delete-card-btn");

deleteCardButton.addEventListener("click", async () => {
    const cardId = detailsModal.dataset.cardId;

    if (!cardId) return;

    const session = readSession();

    if (!session || session.role !== "admin") {
        alert("You do not have permission to delete cards.");
        return;
    }

    const confirmed = confirm(
        "Are you sure you want to delete this card?"
    );

    if (!confirmed) return;

    try {
        const response = await apiFetch(`/cards/${cardId}`, {
            method: "DELETE"
        });

        if (!response.ok) {
            throw new Error(`HTTP error: ${response.status}`);
        }

        detailsModal.hidden = true;
        delete detailsModal.dataset.cardId;
        detailsCard = null;

        await loadCards();

    } catch (error) {
        console.error("Failed to delete card:", error);
        handleApiError(error, "Could not delete the card.");
    }
});


const editCardButton = document.getElementById("edit-card-btn");
const editModal = document.getElementById("edit-modal");
const editCardForm = document.getElementById("edit-card-form");
const cancelEditButton = document.getElementById("cancel-edit-btn");

// Open the edit form with current card information
editCardButton.addEventListener("click", async () => {
    const cardId = detailsModal.dataset.cardId;

    if (!cardId) return;

    try {
        const response = await apiFetch(`/cards/${cardId}`);

        if (!response.ok) {
            throw new Error(`HTTP error: ${response.status}`);
        }

        const card = await response.json();

        document.getElementById("edit-card-title").value = card.title;
        document.getElementById("edit-card-description").value =
            card.description;

        editModal.dataset.cardId = card.id;

        detailsModal.hidden = true;
        editModal.hidden = false;

    } catch (error) {
        console.error("Failed to open edit form:", error);
        handleApiError(error, "Could not load the card for editing.");
    }
});

// Cancel editing
cancelEditButton.addEventListener("click", () => {
    editModal.hidden = true;
    editCardForm.reset();
    delete editModal.dataset.cardId;
});

// Save edited card
editCardForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const cardId = editModal.dataset.cardId;
    if (!cardId) return;

    const title = document.getElementById("edit-card-title").value.trim();
    const description = document
        .getElementById("edit-card-description")
        .value.trim();

    if (!title || title.length > 100 || description.length > 1000) {
        alert("Please check the title and description lengths.");
        return;
    }

    try {
        const response = await apiFetch(`/cards/${cardId}`, {
            method: "PATCH",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                title: title,
                description: description
            })
        });

        if (!response.ok) {
            throw new Error(`HTTP error: ${response.status}`);
        }

        editModal.hidden = true;
        editCardForm.reset();
        delete editModal.dataset.cardId;

        await loadCards();

    } catch (error) {
        console.error("Failed to edit card:", error);
        handleApiError(error, "Could not save changes.");
    }
});


async function checkApiHealth() {
    const statusElement = document.getElementById("api-status");

    try {
        const response = await fetch(`${API_URL}/health`);

        if (!response.ok) {
            throw new Error(`HTTP error: ${response.status}`);
        }

        const data = await response.json();

        if (data.status !== "ok") {
            throw new Error("API is not healthy");
        }

        statusElement.textContent = "● API Online";
        statusElement.style.color = "#16a34a";

    } catch (error) {
        statusElement.textContent = "● API Offline";
        statusElement.style.color = "#dc2626";
        console.error("API health check failed:", error);
    }
}

document.addEventListener("DOMContentLoaded", () => {
    // Health is checked after authentication (see startApp).
});


async function loadComments(cardId) {
    const commentsList = document.getElementById("comments-list");

    try {
        const response = await apiFetch(
            `/cards/${cardId}/comments`
        );

        if (!response.ok) {
            throw new Error(`HTTP error: ${response.status}`);
        }

        const comments = await response.json();

        commentsList.replaceChildren();

        if (comments.length === 0) {
            const message = document.createElement("p");
            message.textContent = "No comments yet.";
            commentsList.appendChild(message);
            return;
        }

        comments.forEach((comment) => {
            const item = document.createElement("div");
            item.className = "comment-item";

            const author = document.createElement("strong");
            author.dir = "auto";
            author.textContent = comment.author;

            const text = document.createElement("p");
            text.dir = "auto";
            text.textContent = comment.text;

            item.appendChild(author);
            item.appendChild(text);
            commentsList.appendChild(item);
        });

    } catch (error) {
        console.error("Failed to load comments:", error);

        if (error && error.status === 403) {
            commentsList.textContent =
                "You do not have permission to view comments.";
        } else if (!error || error.status !== 401) {
            commentsList.textContent = "Could not load comments.";
        }
    }}


const commentForm = document.getElementById("comment-form");

commentForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const cardId = detailsModal.dataset.cardId;
    const text = document.getElementById("comment-text").value.trim();

    if (!cardId || !text) {
        alert("Please enter a comment.");
        return;
    }

    try {
        const response = await apiFetch(
            `/cards/${cardId}/comments`,
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({ text })
            }
        );

        if (!response.ok) {
            throw new Error(`HTTP error: ${response.status}`);
        }

        document.getElementById("comment-text").value = "";
        await loadComments(cardId);

    } catch (error) {
        console.error("Failed to add comment:", error);
        handleApiError(error, "Could not add the comment.");
    }
});



const prdForm = document.getElementById("prd-upload-form");
const prdFileInput = document.getElementById("prd-file");
const prdUseOcr = document.getElementById("prd-use-ocr");
const prdGenerateBtn = document.getElementById("prd-generate-btn");
const prdStatus = document.getElementById("prd-upload-status");
const prdResults = document.getElementById("prd-results");
const prdDraftList = document.getElementById("prd-draft-list");
const prdAmbiguities = document.getElementById("prd-ambiguities");

prdForm.addEventListener("submit", async (event) => {
  event.preventDefault();

  const file = prdFileInput.files[0];

  if (!file) {
    prdStatus.textContent = "Please select a PDF file.";
    return;
  }

  const formData = new FormData();
  formData.append("file", file);

  prdGenerateBtn.disabled = true;
  prdStatus.textContent = "Analyzing PDF and generating cards...";
  prdResults.hidden = true;

  try {
    const response = await apiFetch(
      `/prd/preview?use_ocr=${prdUseOcr.checked}`,
      {
        method: "POST",
        body: formData
      }
    );

    if (!response.ok) {
      let message = `Server error: ${response.status}`;

      try {
        const error = await response.json();
        if (typeof error.detail === "string") {
          message = error.detail;
        }
      } catch (_) {}

      throw new Error(message);
    }

    const breakdown = await response.json();

    prdDraftList.replaceChildren();
    prdAmbiguities.replaceChildren();

    
    for (const card of breakdown.cards) {
      const element = document.createElement("article");
      element.className = "prd-draft-card";
      element.dataset.card = JSON.stringify(card);

      // Checkbox for selecting the card
      const selectLabel = document.createElement("label");
      selectLabel.className = "prd-card-select";

      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "prd-card-checkbox";

      selectLabel.append(checkbox, " Select this card");

      // Card title
      const title = document.createElement("h4");
      title.dir = "auto";
      title.textContent = card.title;

      // Card goal
      const goal = document.createElement("p");
      goal.dir = "auto";
      goal.textContent = card.goal;

      // Source section
      const source = document.createElement("small");
      source.dir = "auto";
      source.textContent = `Source: ${card.prd_section}`;

      element.append(selectLabel, title, goal, source);

      // Advisory duplicate hint: API text is rendered with textContent only
      // (never innerHTML). It never changes the checkbox state or the
      // add-to-board flow, and missing/empty matches render nothing.
      const duplicateView = CardsUi.duplicateMatchesView(
        card.duplicate_matches
      );

      if (duplicateView) {
        const notice = document.createElement("aside");
        notice.className = "prd-duplicate-notice";
        notice.setAttribute("role", "note");

        const heading = document.createElement("strong");
        heading.className = "prd-duplicate-heading";
        heading.dir = "auto";
        heading.textContent = duplicateView.message;

        const matchList = document.createElement("ul");
        matchList.className = "prd-duplicate-matches";

        for (const match of duplicateView.matches) {
          const item = document.createElement("li");
          item.dir = "auto";

          const matchTitle = document.createElement("span");
          matchTitle.className = "prd-duplicate-title";
          matchTitle.dir = "auto";
          matchTitle.textContent = match.title;

          item.appendChild(matchTitle);

          if (match.score !== null) {
            const score = document.createElement("span");
            score.className = "prd-duplicate-score";
            score.textContent = ` — similarity ${match.score}`;
            item.appendChild(score);
          }

          matchList.appendChild(item);
        }

        notice.append(heading, matchList);
        element.append(notice);
      }

      prdDraftList.appendChild(element);
    }

    for (const ambiguity of breakdown.ambiguities) {
      const item = document.createElement("li");
      item.dir = "auto";
      item.textContent = ambiguity;
      prdAmbiguities.appendChild(item);
    }

    prdResults.hidden = false;
    prdStatus.textContent =
      `${breakdown.cards.length} draft cards generated successfully.`;

  } catch (error) {
    prdStatus.textContent = `Error: ${error.message}`;
  } finally {
    prdGenerateBtn.disabled = false;
  }
});


/* Select All Suggested Cards */

const prdSelectAllBtn = document.getElementById("prd-select-all-btn");

prdSelectAllBtn.addEventListener("click", () => {
    const checkboxes = document.querySelectorAll(
        ".prd-card-checkbox"
    );

    const allSelected =
        checkboxes.length > 0 &&
        Array.from(checkboxes).every(checkbox => checkbox.checked);

    checkboxes.forEach(checkbox => {
        checkbox.checked = !allSelected;
    });

    prdSelectAllBtn.textContent = allSelected
        ? "Select All"
        : "Deselect All";
});


/* Add Selected Draft Cards to the Board */

const prdAddSelectedBtn = document.getElementById(
  "prd-add-selected-btn"
);

prdAddSelectedBtn.addEventListener("click", async () => {
  const selectedCheckboxes = document.querySelectorAll(
    ".prd-card-checkbox:checked"
  );

  if (selectedCheckboxes.length === 0) {
    alert("Please select at least one card.");
    return;
  }

  const confirmed = confirm(
    `Add ${selectedCheckboxes.length} selected cards to the board?`
  );

  if (!confirmed) {
    return;
  }

  prdAddSelectedBtn.disabled = true;

  let addedCount = 0;
  let failedCount = 0;

  try {
    for (const checkbox of selectedCheckboxes) {
      const element = checkbox.closest(".prd-draft-card");
      const card = JSON.parse(element.dataset.card);

      const description = [
        `Goal: ${card.goal}`,
        "",
        "Acceptance Criteria:",
        ...card.acceptance_criteria.map(
          criterion => `- ${criterion}`
        ),
        "",
        `Dependencies: ${card.dependencies.join(", ") || "None"}`,
        `Source: ${card.prd_section}`
      ].join("\n").slice(0, 1000);

      try {
        const response = await apiFetch("/cards", {
          method: "POST",
          headers: {
            "Content-Type": "application/json"
          },
          body: JSON.stringify({
            title: card.title.trim(),
            description: description
          })
        });

        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }

        addedCount++;
        element.remove();

      } catch (error) {
        failedCount++;
        console.error("Failed to add draft card:", error);

        if (error && error.status === 401) {
          break;
        }
      }
    }

    await loadCards();

    prdStatus.textContent =
      `${addedCount} cards added to the board. ` +
      `${failedCount} cards failed.`;

    prdSelectAllBtn.textContent = "Select All";

  } finally {
    prdAddSelectedBtn.disabled = false;
  }
});



/* AI Board Assistant Chat */

const assistantChatForm = document.getElementById("assistant-chat-form");
const assistantInput = document.getElementById("assistant-input");
const assistantMessages = document.getElementById("assistant-messages");
const assistantStatus = document.getElementById("assistant-status");
const assistantSendBtn = document.getElementById("assistant-send-btn");

// Only one proposal may be waiting for a decision at a time.
let pendingProposal = null;

function setAssistantChatEnabled(enabled) {
    assistantInput.disabled = !enabled;
    assistantSendBtn.disabled = !enabled;

    if (enabled) {
        assistantInput.focus();
    }
}

function appendAssistantMessage(text, sender) {
    const message = document.createElement("div");

    message.className = `assistant-message ${sender}`;
    message.dir = "auto";
    message.textContent = text;

    assistantMessages.appendChild(message);
    assistantMessages.scrollTop = assistantMessages.scrollHeight;
}

async function readApiError(response) {
    let message = `HTTP ${response.status}`;

    try {
        const data = await response.json();

        if (typeof data.detail === "string") {
            message = data.detail;
        } else if (Array.isArray(data.detail)) {
            message = data.detail
                .map(item => item.msg || JSON.stringify(item))
                .join("; ");
        }
    } catch (_) {
        // Keep the status-based message.
    }

    return message;
}

function describeProposal(proposal) {
    if (proposal.action === "create_card") {
        return `Create a card titled "${proposal.title}".`;
    }

    if (proposal.action === "move_card") {
        const status = String(proposal.status).replaceAll("_", " ");
        return `Move card #${proposal.card_id} to "${status}".`;
    }

    if (proposal.action === "add_comment") {
        return (
            `Add a comment by ${proposal.author} ` +
            `to card #${proposal.card_id}.`
        );
    }

    return "Apply this proposed change.";
}

async function submitProposal(proposal) {
    let url = `${API_URL}/cards`;
    let method = "POST";
    let body = {};

    if (proposal.action === "create_card") {
        body = {
            title: proposal.title,
            description: proposal.description || ""
        };

        if (proposal.assignee) {
            body.assignee = proposal.assignee;
        }

    } else if (proposal.action === "move_card") {
        url = `${API_URL}/cards/${proposal.card_id}`;
        method = "PATCH";
        body = { status: proposal.status };

    } else if (proposal.action === "add_comment") {
        url = `${API_URL}/cards/${proposal.card_id}/comments`;
        method = "POST";
        body = {
            text: proposal.text
        };

    } else {
        throw new Error("Unsupported proposal.");
    }

    const response = await apiFetch(url.replace(API_URL, ""), {
        method: method,
        headers: {
            "Content-Type": "application/json"
        },
        body: JSON.stringify(body)
    });

    if (!response.ok) {
        throw new Error(await readApiError(response));
    }
}

function renderProposal(proposal) {
    const element = document.createElement("div");
    element.className = "assistant-proposal";

    const heading = document.createElement("h4");
    heading.textContent = "Confirm this change";

    const description = document.createElement("p");
    description.textContent = describeProposal(proposal);

    const errorMessage = document.createElement("p");
    errorMessage.className = "proposal-error";
    errorMessage.hidden = true;

    const actions = document.createElement("div");
    actions.className = "assistant-proposal-actions";

    const confirmButton = document.createElement("button");
    confirmButton.type = "button";
    confirmButton.textContent = "Confirm";

    const cancelButton = document.createElement("button");
    cancelButton.type = "button";
    cancelButton.className = "secondary";
    cancelButton.textContent = "Cancel";

    actions.append(confirmButton, cancelButton);
    element.append(heading, description, errorMessage, actions);
    assistantMessages.appendChild(element);
    assistantMessages.scrollTop = assistantMessages.scrollHeight;

    pendingProposal = proposal;
    setAssistantChatEnabled(false);
    assistantStatus.textContent =
        "Review the proposed change, then Confirm or Cancel.";

    confirmButton.addEventListener("click", async () => {
        if (pendingProposal !== proposal) {
            return;
        }

        confirmButton.disabled = true;
        cancelButton.disabled = true;
        errorMessage.hidden = true;
        assistantStatus.textContent = "Saving the confirmed change...";

        try {
            await submitProposal(proposal);

            pendingProposal = null;

            element.classList.add("confirmed");
            heading.textContent = "Change confirmed";
            actions.replaceChildren();

            const result = document.createElement("p");
            result.className = "proposal-result";
            result.textContent = "The board was updated successfully.";
            element.appendChild(result);

            assistantStatus.textContent = "Change saved.";

            await loadCards();

            if (
                !detailsModal.hidden &&
                proposal.action !== "create_card" &&
                String(detailsModal.dataset.cardId) ===
                    String(proposal.card_id)
            ) {
                await showCardDetails(Number(proposal.card_id));
            }

            setAssistantChatEnabled(true);

        } catch (error) {
            errorMessage.textContent =
                `Could not apply the change: ${error.message}`;
            errorMessage.hidden = false;
            assistantStatus.textContent = "The change was not saved.";

            confirmButton.disabled = false;
            cancelButton.disabled = false;
        }
    });

    cancelButton.addEventListener("click", () => {
        if (pendingProposal !== proposal) {
            return;
        }

        pendingProposal = null;

        element.classList.add("cancelled");
        heading.textContent = "Change cancelled";
        actions.replaceChildren();

        const result = document.createElement("p");
        result.className = "proposal-result";
        result.textContent = "No changes were made.";
        element.appendChild(result);

        assistantStatus.textContent =
            "Proposal cancelled. No changes were made.";
        setAssistantChatEnabled(true);
    });
}

assistantChatForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    if (pendingProposal) {
        return;
    }

    const question = assistantInput.value.trim();

    if (!question) {
        return;
    }

    appendAssistantMessage(question, "user");

    assistantInput.value = "";
    setAssistantChatEnabled(false);
    assistantStatus.textContent = "Assistant is thinking...";

    try {
        const response = await apiFetch("/assistant/chat", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                message: question
            })
        });

        if (!response.ok) {
            throw new Error(await readApiError(response));
        }

        const data = await response.json();

        appendAssistantMessage(data.reply, "bot");

        if (data.proposal) {
            renderProposal(data.proposal);
        } else {
            assistantStatus.textContent = "";
            setAssistantChatEnabled(true);
        }

    } catch (error) {
        appendAssistantMessage(
            "Sorry, I couldn't process your message. Please try again.",
            "bot"
        );

        assistantStatus.textContent = `Error: ${error.message}`;
        setAssistantChatEnabled(true);
    }
});



loginForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const username = loginUsernameInput.value.trim();
    const password = loginPasswordInput.value;

    loginError.hidden = true;
    loginSubmitButton.disabled = true;

    try {
        const response = await fetch(`${API_URL}/auth/login`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({ username, password })
        });

        if (!response.ok) {
            throw new Error(
                response.status === 401
                    ? "Invalid username or password."
                    : "Sign in failed. Please try again."
            );
        }

        const data = await response.json();

        let session = {
            token: data.access_token,
            username: data.username,
            role: data.role
        };

        // E2: a login may establish a DIFFERENT identity than the previous
        // session in this browser tab: My Cards must never carry over.
        resetMyCards();
        saveSession(session);
        loginPasswordInput.value = "";
        showApp(session);

        // Batch E1: hydrate the numeric identity from /auth/me immediately
        // after a successful login (authoritative server values). A stale or
        // unreachable identity response keeps the working session; an
        // expired token returns the user to the login screen.
        const hydrated = await hydrateIdentity(session);

        if (!hydrated) {
            return;
        }

        session = hydrated;
        await loadCards();

    } catch (error) {
        loginError.textContent = error.message;
        loginError.hidden = false;
    } finally {
        loginSubmitButton.disabled = false;
    }
});


logoutButton.addEventListener("click", async () => {
    const session = readSession();

    try {
        if (session && session.token) {
            await fetch(`${API_URL}/auth/logout`, {
                method: "POST",
                headers: {
                    "Authorization": `Bearer ${session.token}`
                }
            });
        }
    } catch (error) {
        // Local sign-out must succeed even when the server is unreachable.
    } finally {
        resetMyCards();
        clearSession();
        showLogin();
    }
});


async function startApp() {
    const session = readSession();

    if (!session) {
        showLogin();
        return;
    }

    // Batch E1: when restoring a stored session, resolve the authoritative
    // identity first so the header shows the server's username/role and the
    // numeric id is available for later My Cards use. A stored session that
    // already carries a valid id skips the request; an expired token returns
    // the user to the login screen before the board loads.
    const hydrated = await hydrateIdentity(session);

    if (!hydrated) {
        return;
    }

    showApp(hydrated);
    await checkApiHealth();
    await loadCards();
}

startApp();
