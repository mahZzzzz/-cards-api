# Test Plan — Cards Board

Source of requirements: `spec.md` (Acceptance Criteria section).
Source of tests: `tests/` (pytest + FastAPI `TestClient`).

Ordinary automated runs use an isolated temporary SQLite database provided
by `tests/conftest.py`, so the real `cards.db` is not touched and no
PostgreSQL connection is opened. The PostgreSQL integration modules
(`tests/test_postgres_live*.py`, 24 tests) run only when
`DATABASE_ALLOW_POSTGRES_IN_TESTS=1` is set **and** `CARDS_POSTGRES_TEST_URL`
names the disposable `cards_api_test` database; a guard in `database.py`
refuses any other PostgreSQL target under pytest, and none of them can
open the real `cards.db`.

## Latest reported test run

> **Latest reported run — full default suite, 2026-12-15.**
>
> `python -m pytest tests -q` → **819 passed, 24 skipped** (~100 s).
>
> The 24 skips are exactly the opt-in live PostgreSQL tests
> (`tests/test_postgres_live.py`, `test_postgres_live_api.py`,
> `test_postgres_live_cross_worker.py`,
> `test_postgres_live_comment_delete_race.py`,
> `test_postgres_live_preflight.py`). Their live execution is recorded in the
> branch history (commits `ef5739e`, `ca82e68`, `18e477f`, `daf52ea`: the
> PostgreSQL verification and Batch D commits, run against the disposable
> `cards_api_test` rehearsal database). That execution is opt-in, not part of
> CI, and is not treated as production-cutover evidence.
>
> The warning is a pre-existing PyMuPDF `fitz` deprecation notice, unrelated
> to test outcomes.

## Coverage by acceptance criterion

### AC1 — Creating a card

- **Requirement:** `POST /cards` returns `201`, a server-assigned ID, and status `spec`.
- **Tests:** `test_cards.py::test_create_card`, `test_create_card_with_assignee`
- **Expected result:** `201`; integer `id >= 1`; `status == "spec"`; title/description/assignee echoed back and readable via `GET /cards/{id}`.
- **Status:** Covered.

### AC2 — List, retrieve, update, delete

- **Requirement:** Cards can be listed, retrieved, updated, and deleted.
- **Tests:** `test_cards.py::test_list_cards`, `test_read_card`, `test_update_card`, `test_delete_card`, `test_root_endpoint`, `test_health_check`
- **Expected result:** `GET /cards` returns a list containing the created card; `GET /cards/{id}` returns it; `PATCH` updates only supplied fields; `DELETE` returns `204` with empty body and the card is then `404`.
- **Status:** Covered.

### AC3 — Validation and error responses

- **Requirement:** Invalid input returns `422`; illegal status changes return `409`; missing cards return `404`.
- **Tests:**
  - 422: `test_create_card_with_empty_title`, `test_invalid_card_status`, `test_status_cannot_be_null`, `test_title_length_boundary` (101 chars), `test_description_longer_than_1000_characters_is_rejected`, `test_create_card_with_missing_title_is_rejected`, `test_create_card_with_malformed_json_is_rejected`, `test_create_card_with_wrong_title_type_is_rejected`, `test_comments_assignment.py::test_reject_invalid_comment`, `test_reject_invalid_assignee`, `test_reject_invalid_assignee_on_create`
  - 409: `test_illegal_status_transition`, `test_cannot_transition_from_done`, `test_illegal_status_transitions` (16 parameterized pairs)
  - 404: `test_read_nonexistent_card`, `test_update_nonexistent_card`, `test_delete_nonexistent_card`, `test_comments_assignment.py::test_cannot_comment_on_nonexistent_card`
- **Expected result:** Exact status codes; `{"detail": "Illegal card status transition"}` for 409; `{"detail": "Card not found"}` for 404; `{"detail": "Status cannot be null"}` for null status; rejected writes leave the board unchanged.
- **Status:** Covered.

### AC4 — Full workflow

- **Requirement:** `spec → ready → in_progress → review → done` succeeds.
- **Tests:** `test_cards.py::test_complete_status_workflow`, `test_illegal_status_transitions`, `test_cannot_transition_from_done`, `test_setting_same_status_is_accepted`
- **Expected result:** Each legal step returns `200` and the new status; all 16 illegal pairs return `409` and leave the status unchanged; re-sending the current status returns `200` with an identical payload.
- **Status:** Covered.

### AC5 — Comments

- **Requirement:** Comments can be added and listed, and are removed when their card is deleted.
- **Tests:** `test_comments_assignment.py::test_add_comment_to_card`, `test_list_card_comments`, `test_reject_invalid_comment`; `test_persistence.py::test_delete_card_removes_comments_from_database`, `test_cards_comments_status_and_assignee_survive_restart`
- **Expected result:** `POST` returns `201` with `id`, `card_id`, `author`, `text`; `GET` lists them; deleting the card returns `204` and removes card and comment rows, after which both endpoints return `404`.
- **Status:** Covered.

### AC6 — Assignment

- **Requirement:** An assignee can be set, changed, and removed; blank assignees are rejected.
- **Tests:** `test_comments_assignment.py::test_create_card_with_assignee`, `test_assign_card_to_user`, `test_change_card_assignee`, `test_remove_card_assignee`, `test_reject_invalid_assignee`, `test_reject_invalid_assignee_on_create`
- **Expected result:** Setting/changing returns `200` with the new value; `"assignee": null` returns `200` with `null`; `""` and `"   "` return `422` on create and on `PATCH`.
- **Status:** Covered.

### AC7 — Persistence across restart

- **Requirement:** Cards, statuses, assignees, and comments survive a backend restart.
- **Tests:** `test_persistence.py::test_cards_comments_status_and_assignee_survive_restart`, `test_updates_survive_restart`, `test_application_startup_loads_persisted_state`, `test_tests_use_a_temporary_database`
- **Expected result:** After reloading storage from SQLite, cards, `ready` status, assignee, updated title/description, and comments are intact; a fresh application lifespan loads persisted cards; the active DB path is the temporary test DB.
- **Status:** Covered (restart simulated in-process via `reload_storage_from_db()` plus one fresh `TestClient` lifespan).

### AC8 — IDs are never reused

- **Requirement:** Deleted card and comment IDs are not reused after restart.
- **Tests:** `test_persistence.py::test_ids_are_not_reused_after_delete_and_restart`, `test_existing_database_without_counters_continues_ids`
- **Expected result:** After deleting cards/comments and reloading, the next card and comment IDs are one greater than the last issued IDs; a legacy DB without `counters` resumes from its highest stored IDs.
- **Status:** Covered.

### AC9 — Assistant and PRD preview use board state

- **Requirement:** The board assistant and PRD preview use the persisted board state.
- **Tests:** `test_assistant.py::test_assistant_searches_and_returns_real_board_data`, `test_assistant_proposes_card_creation_without_writing`, `test_create_proposal_treats_null_description_as_empty`, `test_create_proposal_omits_blank_assignee`, `test_text_only_proposal_claim_returns_no_proposal`, `test_assistant_proposes_card_move_without_writing`, `test_assistant_proposes_comment_without_writing`, `test_assistant_rejects_move_for_missing_card`, `test_assistant_rejects_illegal_status_move`, `test_assistant_rejects_invalid_card_proposal`, `test_assistant_rejects_invalid_comment_proposal`, `test_assistant_allows_only_one_proposal`, `test_llm_failure_returns_503_without_writes`, `test_llm_chat_completion_falls_back_to_next_model`, `test_endpoint_falls_back_when_primary_model_fails`; `test_prd_preview.py::test_successful_pdf_preview_with_mocked_ai`, `test_preview_does_not_create_board_cards`, `test_non_pdf_upload_is_rejected`, `test_invalid_pdf_content_is_rejected`, `test_empty_pdf_upload_is_rejected`, `test_unreadable_pdf_returns_422`, `test_oversized_pdf_is_rejected`, `test_invalid_generated_drafts_return_422`
- **Expected result:** Assistant answers from current board data through tool calls, produces read-only proposals (no automatic writes), handles tool/model failures, and returns `503` when all models fail; PRD preview returns drafts/ambiguities without creating cards and enforces `400`/`413`/`422` upload rules.
- **Status:** Covered as of Batch D5. Previously *Partial* because of gaps 6
  and 7 below; `tests/test_db_backed_ai_context.py` now proves the assistant
  and PRD preview answer from independently committed database rows (and that
  the duplicate flag follows the persisted board), with the provider stubbed.

## Remaining coverage gaps

1. **Non-string `assignee`** (e.g. `123`) is not tested on create or `PATCH`, although the validator rejects it in `app/models.py`.
2. **`status` supplied on create** is not tested; the spec only states new cards always start as `spec`, and the current behavior is unverified.
3. **Restart realism:** persistence tests reload in-memory state rather than restarting the OS process. Only `test_application_startup_loads_persisted_state` exercises the application startup path.
4. **Persistence of an assignee removal** across reload is not tested (only assignment/change is persisted), nor is the full workflow persisted beyond `ready`.
5. **Whitespace-only comment `author`/`text`** is not tested (only `""`), and `404` on `GET /cards/{id}/comments` is tested only for a deleted card, not a never-existing card.
6. **Assistant board persistence.** ~~assistant tests populate the board
   in-process and do not reload storage first~~ — **Closed by Batch D5**:
   `tests/test_db_backed_ai_context.py` drives both AI routes against rows
   committed through independent connections and asserts the stale cache
   mirror never decides the answer.
7. **PRD duplicate detection.** ~~`similar_cards` is always mocked to `[]`~~ —
   **Closed by Batch D5**: `test_prd_preview_duplicate_flag_follows_the_committed_board`
   uses a `similar_cards` fake that consumes the DB-backed existing cards.

## Coverage added after the original plan (PostgreSQL/Alembic and Batch D1–D5)

The suite grew well beyond the original plan during this branch (verified:
819 passed / 24 skipped, 2026-12-15). New families, by area:

- **Backend selection and safety guards:** `test_database_config.py` (URL
  parsing, fail-fast, pytest PG refusal), `test_postgres_live_guard.py`
  (offline meta-tests of the opt-in gate itself).
- **Dialect seam and adapter (offline, fake driver):** `test_sql_execution.py`,
  `test_postgres_adapter.py`, `test_postgres_sql_compat.py`.
- **Alembic:** `test_alembic_schema.py` (SQLite online + real-`cards.db`
  refusal + schema parity), `test_alembic_postgres.py` (offline DDL rendering,
  online-PG refusal).
- **Startup preflight:** `test_postgres_preflight.py` (rejection matrix,
  message redaction, anti-drift pins against the Alembic head).
- **Data migration:** `test_data_migration.py` (engine + CLI against a fake
  target; source immutability, redaction, rollback, counters, sequences).
- **Concurrency and event loop:** `test_concurrency_safety.py`,
  `test_event_loop_nonblocking.py`.
- **Batch D1–D5 database-authoritative paths:**
  `test_db_backed_card_reads.py`, `test_db_backed_card_writes.py`,
  `test_db_backed_comments.py`, `test_db_backed_ai_context.py`,
  `test_cross_worker_consistency.py` (independent same-process connections
  and threads; SQLite `BEGIN IMMEDIATE` serialization).
- **Opt-in live PostgreSQL (the 24 skips, requiring a real server):**
  `test_postgres_live.py` (repository truth on a real server, including
  rollback/counter semantics and placeholder translation),
  `test_postgres_live_api.py` (full FastAPI lifespan/HTTP/auth/quota stack
  over PostgreSQL), `test_postgres_live_cross_worker.py` (row-lock races),
  `test_postgres_live_comment_delete_race.py` (FK lock order),
  `test_postgres_live_preflight.py` (read-only live preflight).

Known remaining holes relevant to a future cutover (deliberately out of scope
of this plan's original ACs): no automated live-server test of
`app/data_migration`; PostgreSQL branches of `repository.update_card` /
`delete_card` are pinned offline only by source-shape assertions, with real
behaviour proven exclusively by the skipped live modules; no offline test
composes a failed PostgreSQL preflight with application startup; and the
OS-process restart realism of gap 3 still stands.

## Out of scope of `spec.md` (tested behaviors)

Assistant proposals (`propose_*`), LLM `503` handling and model fallback, and the PRD `422` unreadable-PDF response go beyond the written acceptance criteria. They are documented here as additional safety tests, not spec requirements.
