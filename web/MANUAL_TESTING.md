# Manual Vue UI testing environment (B2.6c-5b-1)

A local-only launcher that starts the Vue 3 development app against a **real,
disposable FastAPI + SQLite backend** so a human tester can check functionality,
accessibility, Persian/RTL rendering and responsive layout in a browser.

It is intentionally not part of `npm test`, `npm run build`, `npm run dev` or CI.
Nothing starts it automatically; an operator runs one command and stops it when
finished.

> **Automated coverage update (B2.6c-5b-2):** Most checklist items below now
> have automated browser regression coverage (66 mock-browser tests including
> `web/e2e/acceptance-audit.spec.ts`, 7 isolated real-FastAPI smoke tests and
> 5 production-build proxy smoke tests). Use the coverage matrix in
> `web/e2e/FINDINGS.md` section 7 to see what is already automated; this manual
> pass remains required for human judgement on the deployed staging build
> (cross-browser keyboard/focus review, real screen-reader pass, visual/contrast
> review, actual browser zoom/text scaling, native mobile controls/confirm
> dialogs and staging integration with approved PRD/Assistant fixtures).
> Automated tests do not close P0-5 or replace a WCAG audit.

## Safety guarantees

The launcher reuses the B2.6c-3a/3b disposable isolation model
(`scripts/integration/isolated_env.py`, `seed_isolated_db.py`,
`serve_isolated_api.py`, `vite-real-api-server.mjs`):

- Creates a brand-new temporary directory **outside the repository** (for
  example `%TEMP%\cards-manual-ui-xxxxxxxx`) with a disposable
  `manual-cards.db` inside it.
- Disables `python-dotenv` **before** any backend module import, so the
  repository `.env` is never read.
- Forces `APP_ENV=test` and an explicit child `DATABASE_URL` pointing at the
  disposable SQLite file; PostgreSQL is never configured.
- Blanks `GROQ_API_KEY`, `OPENAI_API_KEY`, `GROQ_MODELS` and `TESSERACT_CMD`,
  and sets `HF_HUB_OFFLINE`/`TRANSFORMERS_OFFLINE`, so PRD/Assistant/OCR paths
  cannot reach real LLM, embedding or OCR services.
- Binds every service to `127.0.0.1` only, on dedicated ports `5194` (Vue) and
  `5195` (FastAPI). Ports `8000`, `4173`, `5173`, `5180`, `5181`, `5190`–`5193`
  are refused.
- Refuses to start when isolation cannot be guaranteed: the temp directory
  resolves inside the repository, the OS temp directory is inside the
  repository, the database file already exists or is the repository `cards.db`,
  a required port is busy, or the shared isolation guards reject the
  environment.
- Records the repository `cards.db` size/mtime before startup and verifies it
  again at shutdown; the launcher never opens that file.
- On shutdown, stops both child processes and deletes the temporary directory
  (database, Vite cache) before printing `[manual-ui] shutdown complete.`

The disposable data is synthetic only: three users, six cards (including
Persian content) and one comment, created by the existing
`scripts/integration/seed_isolated_db.py`.

## Prerequisites

- Node.js 24 with `web/node_modules` installed (`npm ci` in `web/`).
- The repository Python virtual environment with backend dependencies
  (`.venv/`). Override the interpreter with `CARDS_SMOKE_PYTHON` if needed.

## Start (Windows PowerShell)

```powershell
cd C:\Users\Asus\Desktop\cards-api\web
npm run manual:ui
```

Startup prints the isolation preflight, seeds the disposable database, starts
both services, and then prints a banner. Leave the terminal running.

## Browser URL

```
http://127.0.0.1:5194
```

## Synthetic login credentials

These accounts exist only in the disposable database and are deleted on
shutdown. They are not real application credentials.

| Role | Username | Password |
| --- | --- | --- |
| admin | `smoke-admin` | `smoke-admin-pass-123` |
| member | `smoke-member` | `smoke-member-pass-123` |
| agent | `smoke-agent` | `smoke-agent-pass-123` |

The backend session is per-tab (`sessionStorage` key `cardsBoardSession`), so
open a new tab to test a different role cleanly, or log out first.

## Shutdown

1. Press **Ctrl+C** in the terminal running `npm run manual:ui`.
2. Wait for these lines:

   ```
   [manual-ui] stopping Vue dev server...
   [manual-ui] stopping isolated FastAPI...
   [manual-ui] disposable temp directory removed: ... (exists=false)
   [manual-ui] repository cards.db unchanged (never opened by this run).
   [manual-ui] shutdown complete.
   ```

3. Confirm `http://127.0.0.1:5194` no longer responds.

Alternative explicit stop: type `stop` (or `quit`) and press Enter in the
launcher terminal. End-of-input alone never stops the environment.

If the terminal is force-closed or the machine crashes, both ports may stay
bound and the temporary directory may remain. Recover by stopping any leftover
`node`/`python` process that owns ports `5194`/`5195` (for example
`Get-NetTCPConnection -LocalPort 5194,5195 | Select-Object OwningProcess`), then
delete the printed `cards-manual-ui-*` directory. Never delete the repository
`cards.db`.

## Manual testing checklist

Automated suites already cover the happy paths; this pass is for the human
judgement items in `e2e/FINDINGS.md` section 6. Use a disposable session only.
Each section below notes the B2.6c-5b-2 automated coverage and what still
requires manual inspection.

### Functional smoke (desktop)

*Automated:* login/logout/reload, board/card lifecycle, My Cards, comments, assignment, role permissions (including the isolated real-API agent browser flow), health indicator and core error contracts. *Manual focus:* full journey with approved PRD/Assistant fixtures and real staging services (not available in this local environment).

- [ ] Login as `smoke-member`; the header shows the identity and
      `● API Online`; the five Board columns load with synthetic cards.
- [ ] Open a card (mouse and Enter/Space): details, assignee and comments load;
      the seeded Persian comment is readable.
- [ ] Create a card, edit it, advance it with Next Stage, assign/unassign it,
      add a comment, then delete it as `smoke-admin` after a confirmation.
- [ ] Toggle My Cards on/off and confirm the filter follows later mutations.
- [ ] Log in as `smoke-agent`; verify `spec → ready` and `review → done`
      transitions are not offered, and that a `403` keeps the session usable.
- [ ] Log out; reload the tab and confirm the session does not come back.

### Desktop layout (1280px and wider)

*Automated:* 1280px column width/alignment, header bounds, dialog centering, no document overflow and long-text wrapping. *Manual focus:* visual parity, fonts, theme, browser chrome and actual zoom/device scale.

- [ ] Columns are evenly sized, board scrolling is horizontal only when needed,
      and the header/controls stay aligned.
- [ ] Long card titles, descriptions and comments wrap instead of widening the
      page; no horizontal document scrollbar appears.
- [ ] Dialogs are centered, scroll internally when tall, and never clip actions.

### Responsive layout (tablet 768px, mobile 375px and 320px)

*Automated:* 768/375/320px no-overflow and bounds checks for login, header, PRD, Assistant, Create Card and Card Details; touch-target dimensions; action wrapping; PRD file bounds; tall-dialog internal scroll at 375x420; production-build 375px mobile flow. *Manual focus:* native file input/confirm appearance, real mobile device/touch testing and visual review under actual browser zoom.

- [ ] DevTools device emulation at 768px, 375px and 320px: login, board,
      Create Card, Card Details, PRD Preview and Assistant remain usable.
- [ ] Card Details action buttons wrap inside the dialog at 320px; the PRD file
      input stays inside its form.
- [ ] No element overflows the viewport; modals scroll rather than clip; touch
      targets remain tappable.
- [ ] Browser zoom at 200% (and 400% reflow where applicable) keeps content
      readable with no clipped controls.

### Keyboard navigation and focus

*Automated:* authenticated Tab/Shift+Tab order (header/PRD/Assistant/My Cards/board controls), custom focus outline checks, keyboard My Cards toggle, Space-open card + Escape focus restore, keyboard logout/reload and mobile focus flow in the production build. *Manual focus:* cross-browser keyboard pass (Chrome/Edge/Firefox/Safari) and control-by-control visual focus review on staging.

- [ ] Tab/Shift+Tab reaches every control in a logical order on login, header,
      board, dialogs and assistant; no keyboard trap.
- [ ] Every focused control shows the custom visible focus outline.
- [ ] Cards open with Enter/Space; My Cards and header controls work by keyboard.
- [ ] Focus enters a dialog when it opens, cycles inside it, and returns to the
      triggering control (or a stable fallback) after close/cancel/save/delete.

### Dialogs and Escape/backdrop

*Automated:* Create Card focus trap/cancel/backdrop and in-flight focus retention with blocked Escape/backdrop; comment-saving busy focus/dismissal and error focus; admin delete confirm cancel and in-flight focus; existing edit/delete/Assistant/PRD focus regressions. *Manual focus:* native `confirm()` keyboard/screen-reader behavior and staging modal visual check.

- [ ] Escape and backdrop click close idle dialogs; native confirmation dialogs
      are keyboard-operable.
- [ ] During an in-flight save/comment/delete, the dialog keeps focus and
      Escape/Close/backdrop do not dismiss it; busy controls are disabled.
- [ ] Error and success messages receive focus where expected and are announced.

### Persian/RTL and mixed content

*Automated:* Persian/mixed-direction/ZWNJ/em-dash content in card titles/descriptions, comments, assignee rows and errors; computed RTL/LTR direction and logical text preservation; 375px long-comment wrapping; production-build RTL check. *Manual focus:* human bidi/typography review and screen-reader Persian reading/pronunciation.

- [ ] Persian card titles, descriptions, comments, assignee text and status
      messages render right-to-left with correct bidi order.
- [ ] Mixed Persian/Latin/number/URL text keeps logical order and direction.
- [ ] Long unbroken strings wrap with no horizontal page scroll at 320px/375px.
- [ ] ZWNJ (`نیم‌فاصله`) and em-dash copy render correctly.

### Screen reader spot check (optional but recommended)

*Automated:* presence and values of landmarks/headings/region names/form labels/error associations/dialog `aria-modal`/`aria-labelledby`/`role=status/alert/log/note` and PRD draft checkbox names. *Manual focus:* real assistive-technology pass (NVDA, JAWS, VoiceOver, TalkBack) confirming announcement order, no duplicate noise and correct Persian direction.

- [ ] Landmarks/headings/labels are announced; dialogs expose names and
      descriptions; PRD draft checkboxes include their draft titles.
- [ ] `role="status"`/`role="alert"` updates are announced without duplicate
      noise, and Persian content is read with the correct direction.

### Known limitations in this environment

- PRD Preview and Board Assistant need real PDF/OCR or LLM services and are not
  exercised here; only their loading/validation surfaces can be inspected.
  Automated tests use disposable mock responses for those surfaces; no real
  LLM/PDF/OCR service is called.
- This is a Vite dev server over plain loopback HTTP. It does not validate
  nginx/TLS/CSP production serving, PostgreSQL, or cross-browser parity. The
  deployed-staging checklist in `e2e/FINDINGS.md` section 6 and the automated
  coverage/remaining-manual matrix in section 7 still apply.
- Browser regression runs use one local Chrome channel and viewport-equivalent
  zoom; they do not replace an actual browser zoom, cross-browser or
  screen-reader/visual pass. P0-5 remains open until that deployed-staging pass
  is recorded.
- The dev server logs one `404` console message for `/favicon.ico` because the
  workspace has no favicon asset. This is pre-existing dev-server behavior, not
  a backend or launcher failure; ignore it during manual checks.
