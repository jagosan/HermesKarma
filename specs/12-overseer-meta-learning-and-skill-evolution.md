# Spec 12: Overseer Meta-Learning & Automated Skill-Evolution Loop

- **ID:** `SPEC-HK-012` / `TASK-HK-154`
- **Project:** HermesKarma (`api/services/overseer_service.py`, `api/routes/overseer.py`, `api/static/app.js`, `api/static/index.html`) + Governor/Runner (`/home/jagosan/scripts/cr_governor.py`, `/home/jagosan/scripts/cr_runner.py`)
- **Preceding Specs:** Spec 10 (Overseer Control Plane), Spec 11 (Drag-and-Drop, Feedback Loop & Spec-Aware Test URLs)
- **Recommended Engine:** `tigger`

---

## 1. Executive Summary & Closed-Loop Thesis

Currently, operational learnings (new pitfalls, workflow fixes, IP rules, UI conventions) only make it into durable skills (`~/.hermes/skills/`) when the operator manually asks *"is there something generally applicable from this interaction?"*

**Spec 12** embeds that meta-question directly into the **Overseer & Christopher Robin machinery** at three lifecycle events, surfacing distilled, non-bloating **Candidate Rules** in the HermesKarma Overseer UI for 1-click `[Apply to Skill]` or `[Dismiss]`:

1. **Operator Feedback Reflection (`requeue_with_feedback`):** When an operator sends a spec back to the queue with feedback, evaluate whether the critique encodes a generalizable invariant (not just a one-off typo) and propose a skill patch.
2. **Stall & Circuit-Breaker Postmortem (`cr_runner.py` / `cr_governor.py`):** When `cr_runner` trips `/home/jagosan/.hermes/runner_paused` or recovers from `stall_count >= 2` / `PHASE_FAILED`, emit a structured postmortem event and draft a candidate pitfall if not already documented.
3. **Spec Completion Distillation (`spec_queue_runner.py finish`):** On spec completion, scan `## Operator Review Feedback`, `cr_runner_state.json` retries, and delegation transcripts (`~/.hermes/cache/delegation/live/`) to propose 1–2 high-signal skill rules.

---

## 2. Data Model & Candidate Store

- **Store Path:** `/home/jagosan/.hermes/overseer_learnings.json` (atomic JSON array of `CandidateLearning` objects):
  ```json
  {
    "id": "learn-20261129-001",
    "source": "feedback | stall_postmortem | spec_finish",
    "spec_id": "SPEC-PLAY-041",
    "target_skill": "homelab/pantheon-swarm",
    "title": "Short rule title",
    "rationale": "Why this friction occurred and how the rule prevents recurrence",
    "proposed_rule": "- **Rule Name:** Imperative/declarative rule text...",
    "status": "pending | applied | dismissed",
    "created_at": "2026-11-29T21:00:00Z"
  }
  ```
- **Deduplication & Anti-Bloat Gate:** Before adding a candidate, check existing `SKILL.md` headings and pending `overseer_learnings.json` entries via normalized token similarity so duplicate rules are suppressed.

---

## 3. Phased Implementation

### Phase 1: Learnings Store & Reflection Hook (`/home/jagosan/scripts/cr_learnings.py`, `cr_governor.py`, `cr_runner.py`)
- Create `/home/jagosan/scripts/cr_learnings.py`:
  - `propose_learning(source, spec_id, context_text, target_skill="homelab/pantheon-swarm")`: invokes a bounded local/cheap reflection prompt (with deterministic fallback) asking *"Is there a generalizable rule here for future runs?"* and writes a `CandidateLearning` to `/home/jagosan/.hermes/overseer_learnings.json` if novel.
  - `apply_learning(learning_id)`: appends `proposed_rule` cleanly to the target `SKILL.md` under `## Code Generation Pitfalls & Strict Contracts` (or appropriate section) and marks `status: "applied"`.
  - `dismiss_learning(learning_id)`: marks `status: "dismissed"`.
- Hook `cr_runner.py` recovery / pause transitions and `cr_governor.py reflect --spec <ID>` to invoke `cr_learnings.py`.

### Phase 2: Overseer Backend API (`api/services/overseer_service.py`, `api/routes/overseer.py`)
- Extend `overseer_service.get_state()` to include `"learnings": [...]` (pending items from `/home/jagosan/.hermes/overseer_learnings.json`).
- Trigger `cr_learnings.propose_learning("feedback", spec_id, feedback)` asynchronously (non-blocking) inside `requeue_with_feedback()` when `extract_learning=True` (default `True`).
- Add `apply_learning` and `dismiss_learning` actions to `/api/overseer/action`.

### Phase 3: Overseer UI "Proposed Learnings" Card (`api/static/index.html`, `api/static/app.js`)
- Add a **"Proposed System Learnings"** card on `#tab-overseer` (visible whenever `pending` learnings > 0, with badge count):
  - Displays `title`, `source` + `spec_id` pill, `target_skill`, `rationale`, and a clean preview of `proposed_rule`.
  - Action buttons: **`[Apply to Skill]`** (emerald) and **`[Dismiss]`** (slate), updating immediately with toast confirmation.
- In `#overseerDetailDrawer`'s feedback panel, add a checked-by-default `"Extract generalizable learning"` checkbox.

### Phase 4: Verification & Service Reload (`tests/test_overseer.py`)
- Unit tests covering `overseer_learnings.json` CRUD, deduplication, `apply_learning` skill patching (against a temp `SKILL.md` fixture), `dismiss_learning`, and `get_state()` serialization.
- Run `pytest tests/test_overseer.py` and restart `hermes-karma.service`.

---

## 4. Acceptance Criteria
1. Sending feedback on a spec in the Overseer modal automatically evaluates whether a generalizable learning exists and surfaces it in the **Proposed System Learnings** card.
2. Clicking **`[Apply to Skill]`** cleanly patches the target `SKILL.md` and marks the candidate applied; clicking **`[Dismiss]`** hides it permanently.
3. Runner stall recoveries (`runner_paused` $\to$ resume) automatically record a candidate postmortem rule if not already covered.
4. `pytest tests/test_overseer.py` passes 100%.
