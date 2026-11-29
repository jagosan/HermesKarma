# Spec 11: Overseer Kanban Drag-and-Drop, Spec-Aware Test Links & Review Feedback Loop

- **ID:** `SPEC-HK-011` / `TASK-HK-149`
- **Project:** HermesKarma (`api/services/overseer_service.py`, `api/routes/overseer.py`, `api/static/app.js`, `api/static/index.html`, `tests/test_overseer.py`)
- **Preceding Specs:** Spec 10 (Christopher Robin Overseer & Dynamic Spec Queue Control Plane)
- **Recommended Engine:** `tigger` (parallelized across backend, frontend, and test suite)

---

## 1. Executive Summary & Operator Pain Points

Operator review of the HermesKarma Overseer & Queue UI (`https://karmes.jagosan.com`) identified three workflow gaps:

1. **Backlog vs. Queued vs. Expedited Semantics & Drag-and-Drop:**
   - `📥 Backlog` holds unvetted/early ideas that are *not* yet shovel-ready.
   - `⏳ Queued` holds shovel-ready specs actively waiting in line for autonomous execution.
   - `🚨 Expedited` holds `#p0` line-jumping overrides.
   - Currently, the Kanban board only exposes an `Expedite` button and lacks drag-and-drop or a `Queue` action to promote items from `Backlog` $\to$ `Queued` (or reorder/park specs across `Backlog`, `Queued`, `Expedited`, and `Paused`).
2. **Spec-Aware "Where It Is Available & How To Test" Links:**
   - Currently `overseer_service.py` hardcodes `"Lunar Frontier Web Client" -> http://localhost:5173` and `npm run dev` for **every** `playground` spec, even standalone sub-games (`games/mandalorian` on `:5175`, `games/lunar-frontier` on `:5174`, or root lobby on `:5173`).
   - The dossier builder must inspect the spec ID, spec markdown metadata (`**Target Port:**`, `Verification Suite:`, `games/<subdir>`), and workspace to generate **accurate per-spec URLs and test commands** (e.g. `games/mandalorian`: `:5175` + `npm test && npm run smoke`; `games/lunar-frontier`: `:5174` + `https://playground.jagosan.com`).
3. **In-Modal Review Feedback & Re-Queue Loop:**
   - Currently the Spec Details modal (`#overseerDetailDrawer`) only offers `Close` and `Approve & Archive`.
   - Operators need a **Feedback / Request Changes** textarea and **"Send Back to Queue"** button (plus optional "Expedite" toggle) directly inside the modal so review notes are persisted to the spec file (`## Operator Review Feedback`) and the spec is moved cleanly back into `⏳ Queued` (or `🚨 Expedited`) for the Pantheon swarm to act on.

---

## 2. Architecture & Subsystem Specifications

### Phase 1: Backend Kanban Column Move & Feedback Re-Queue (`api/services/overseer_service.py`, `api/routes/overseer.py`)
- **`move_spec(spec_id: str, target_column: str)`:**
  - Accepts `target_column` in `{"backlog", "queued", "expedited", "paused"}` (mapped to canonical headers `📥 Backlog`, `⏳ Queued`, `🚨 Expedited`, `⏸️ Paused`).
  - Uses `_move_card_in_board(...)` to move the card atomically, strips `#p0` if demoting out of `Expedited` (or sets `#p0` if moving to `Expedited`), and commits to the Obsidian vault (`chore(spec-queue): move <spec_id> to <column>`).
- **`requeue_with_feedback(spec_id: str, feedback: str, expedite: bool = False)`:**
  - Validates non-empty `feedback` text.
  - Resolves the spec markdown file on disk (`workspace / spec_rel_path`), appends or updates a `## Operator Review Feedback` section with ISO timestamp and the operator's feedback bullet.
  - Moves the card in `Kanban-Spec-Queue.md` from its current column (typically `🧪 Review & Ready to Test`) to `⏳ Queued` (or `🚨 Expedited` if `expedite=True`), unchecks `[x]` $\to$ `[ ]`, appends `#feedback-pending`, and commits both vault/repo changes cleanly.
- **API Route (`api/routes/overseer.py`):**
  - Extend `OverseerActionRequest` with optional `target_column: Optional[str]`, `feedback: Optional[str]`, `expedite: Optional[bool]`.
  - Wire `move_spec` and `requeue_with_feedback` into `/api/overseer/action`.

### Phase 2: Spec-Aware Availability URLs & Test Instructions (`api/services/overseer_service.py`)
- Replace the hardcoded `playground` `5173` fallback in `get_spec_detail()` with spec-aware resolution:
  - Parse `spec_content` for `games/<subproject>` (e.g., `games/mandalorian`, `games/lunar-frontier`), `**Target Port:** \`(\d+)\``, and `Verification Suite:` paths.
  - If `mandalorian` or `SPEC-PLAY-040..043`:
    - Check if `games/mandalorian/src/client/main.ts` exists: if present, include `{"label": "Mandalorian / Frontier Client", "url": "http://localhost:5175"}`; otherwise note `"Smoke-test only (browser client pending SPEC-PLAY-041)"` and omit dead browser links.
    - Set `test_instructions`: `"cd /home/jagosan/repos/playground/games/mandalorian && npm test && npm run smoke"` (plus `npm run client` when `main.ts` exists).
  - If `lunar-frontier` or `SPEC-PLAY-025..039`:
    - Include `{"label": "Lunar Frontier Web Client", "url": "http://localhost:5174"}` and `{"label": "Tailscale Frontier", "url": "https://playground.jagosan.com"}`.
    - Set `test_instructions` to `cd /home/jagosan/repos/playground/games/lunar-frontier && npm run client` + detected smoke script.
  - Otherwise (root Playground Lobby):
    - Include `{"label": "Playground 3D Lobby", "url": "http://localhost:5173"}`.

### Phase 3: Frontend Drag-and-Drop Kanban & Feedback Modal (`api/static/app.js`, `api/static/index.html`)
- **Drag-and-Drop (`renderOverseerKanban()`):**
  - Add `draggable="true"`, `ondragstart`, and visual drag-hover ring highlights to cards and dropzone columns (`backlog`, `queued`, `expedited`, `paused`).
  - Dropping a card onto another column calls `overseerAction('move_spec', specId, { target_column })` and refreshes the board immediately.
  - Add a compact `[Queue]` button on `📥 Backlog` cards alongside `[Expedite]` for 1-click mobile/touch promotion to `⏳ Queued`.
- **Feedback UI in Spec Details Modal (`#overseerDetailDrawer`):**
  - Add a **"Request Changes / Send Feedback to Queue"** collapsible or inline panel inside `#overseerDetailDrawer`:
    - `<textarea id="overseerFeedbackInput" placeholder="Describe what needs to be changed or fixed...">`
    - Checkbox: `Expedite (#p0)`
    - Button: **`Send Back to Queue`** (`bg-amber-600 hover:bg-amber-500`) invoking `overseerAction('requeue_with_feedback', currentOverseerDetailSpecId, { feedback, expedite })`, showing toast confirmation, and closing/refreshing the board.

### Phase 4: Verification & Live Service Reload (`tests/test_overseer.py`)
- Add unit tests in `tests/test_overseer.py` covering:
  - `move_spec` across `backlog` $\leftrightarrow$ `queued` $\leftrightarrow$ `expedited` $\leftrightarrow$ `paused`.
  - `requeue_with_feedback` writing `## Operator Review Feedback` to the spec file and moving the card to `⏳ Queued` / `🚨 Expedited`.
  - Spec-aware `get_spec_detail()` URL & command resolution for `mandalorian` (`:5175` / smoke-only), `lunar-frontier` (`:5174`), and root `playground` (`:5173`).
- Run `pytest tests/test_overseer.py` (100% green) and restart `hermes-karma.service` so `https://karmes.jagosan.com` reflects the changes live.

---

## 3. Acceptance Criteria
1. Dragging a card from `📥 Backlog` to `⏳ Queued` (or clicking `[Queue]`) moves it cleanly in `Kanban-Spec-Queue.md` and persists across refresh.
2. Opening a Mandalorian spec detail modal no longer mislabels it as `Lunar Frontier Web Client` on `:5173`; it shows accurate subproject test commands and `:5175` status.
3. Typing feedback in the Spec Details modal and clicking **Send Back to Queue** appends the feedback to the spec file and moves the spec into `⏳ Queued`.
4. `pytest tests/test_overseer.py` passes all tests.
