"""Tests for the SPEC-HK-012 Phase 1 meta-learning store & reflection hook.

Covers /home/jagosan/scripts/cr_learnings.py (store CRUD, dedup, apply /
dismiss skill patching, deterministic + injected-LLM reflection) and the
cr_runner.py / cr_governor.py hooks.  Fully deterministic: the network LLM
path is disabled via env and exercised through an injected callable only.
"""
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(os.environ.get("CR_LEARNINGS_SCRIPTS_DIR",
                                  "/home/jagosan/scripts"))


def _load_script(name: str):
    """Load a script from the scripts dir as an isolated module."""
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location(
        f"hk012_{name}", SCRIPTS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cl = _load_script("cr_learnings")


class _TempHermesEnv(unittest.TestCase):
    """Base: isolates store + skills dir into a tempdir, kills the LLM path."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hk012_test_"))
        self.store = self.tmp / "overseer_learnings.json"
        self.skills = self.tmp / "skills" / "homelab" / "pantheon-swarm"
        self.skills.mkdir(parents=True)
        (self.skills / "SKILL.md").write_text(
            "# Pantheon Swarm Orchestrator\n\n"
            "## Code Generation Pitfalls & Strict Contracts\n\n"
            "- **Existing Rule:** Do the thing that already exists.\n\n"
            "## Next Section\n\nbody text\n",
            encoding="utf-8")
        self._env_patches = {
            "OVERSEER_LEARNINGS_PATH": str(self.store),
            "HERMES_SKILLS_DIR": str(self.tmp / "skills"),
            "HERMES_HOME_DIR": str(self.tmp),
            "CR_LEARNINGS_DISABLE_LLM": "1",
            "HERMES_BOARD": os.environ.get("HERMES_BOARD", ""),
        }
        self._saved_env = {}
        for k, v in self._env_patches.items():
            self._saved_env[k] = os.environ.get(k)
            if v:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)


def _seed_store(entries):
    cl.save_learnings(entries)


FRICTION = ("Runner auto-paused after llama-server crash: container restart "
            "loop with port 11434 bind error detected during 177B model load")


class TestStoreCrud(_TempHermesEnv):

    def test_load_missing_store_returns_empty(self):
        self.assertEqual(cl.load_learnings(), [])

    def test_load_corrupt_store_returns_empty(self):
        self.store.write_text("{{{not json at all", encoding="utf-8")
        self.assertEqual(cl.load_learnings(), [])

    def test_propose_creates_candidate_with_required_fields(self):
        entry = cl.propose_learning("stall_postmortem", "SPEC-HK-012", FRICTION)
        self.assertIsNotNone(entry)
        for field in ("id", "source", "spec_id", "target_skill", "title",
                      "rationale", "proposed_rule", "status", "created_at"):
            self.assertIn(field, entry)
        self.assertEqual(entry["status"], "pending")
        self.assertEqual(entry["source"], "stall_postmortem")
        self.assertEqual(entry["spec_id"], "SPEC-HK-012")
        self.assertEqual(entry["target_skill"], "homelab/pantheon-swarm")
        self.assertRegex(entry["id"], r"^learn-\d{8}-\d{3}$")
        self.assertTrue(self.store.exists())
        stored = cl.load_learnings()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["id"], entry["id"])

    def test_propose_sequential_ids_per_day(self):
        first = cl.propose_learning(
            "stall_postmortem", "SPEC-A",
            "Crash loop on engine swap: timeout timeout crash while loading "
            "weights from NVMe into unified memory")
        second = cl.propose_learning(
            "feedback", "SPEC-B",
            "The operator flagged invalid artifact paths missing from the "
            "production bundle bundle output")
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertTrue(second["id"].endswith("-002"))

    def test_pending_learnings_filters_by_status(self):
        _seed_store([
            {"id": "learn-1", "status": "pending"},
            {"id": "learn-2", "status": "applied"},
            {"id": "learn-3", "status": "dismissed"},
        ])
        pending = cl.pending_learnings()
        self.assertEqual([e["id"] for e in pending], ["learn-1"])


class TestDedup(_TempHermesEnv):

    def test_duplicate_context_suppressed(self):
        first = cl.propose_learning("stall_postmortem", "SPEC-X", FRICTION)
        second = cl.propose_learning("stall_postmortem", "SPEC-X", FRICTION)
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(len(cl.load_learnings()), 1)

    def test_rule_already_in_skill_suppressed(self):
        (self.skills / "SKILL.md").write_text(
            "# Skill\n\n## Code Generation Pitfalls & Strict Contracts\n\n"
            + FRICTION + "\n", encoding="utf-8")
        self.assertIsNone(
            cl.propose_learning("stall_postmortem", "SPEC-X", FRICTION))

    def test_distinct_rules_not_suppressed(self):
        a = cl.propose_learning(
            "feedback", "SPEC-A",
            "Operator critique: always sanitize quotes and newlines inside "
            "terminal tool parameters before quoting shell arguments")
        b = cl.propose_learning(
            "spec_finish", "SPEC-B",
            "Completion note: regenerate the icon favicon assets whenever the "
            "manifest manifest theme colors change in the PWA bundle")
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        self.assertNotEqual(a["id"], b["id"])

    def test_non_generalizable_context_without_signals_rejected(self):
        self.assertIsNone(cl.propose_learning(
            "spec_finish", "SPEC-Q",
            "The pipeline completed smoothly and everything worked fine today"))

    def test_tiny_context_rejected(self):
        self.assertIsNone(cl.propose_learning("feedback", "SPEC-Q", "ok"))


class TestReflection(_TempHermesEnv):

    def test_injected_llm_fields_used_verbatim(self):
        reply = json.dumps({
            "generalizable": True,
            "title": "Widget calibration rule",
            "rationale": "Widgets drift between runs.",
            "proposed_rule": ("- **Widget Calibration:** Always recalibrate "
                              "widget offsets before phase dispatch."),
        })
        entry = cl.propose_learning("spec_finish", "SPEC-L", FRICTION,
                                    llm=lambda ctx: reply)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["title"], "Widget calibration rule")
        self.assertIn("Always recalibrate widget offsets",
                      entry["proposed_rule"])

    def test_llm_says_not_generalizable_no_entry(self):
        entry = cl.propose_learning("spec_finish", "SPEC-L", FRICTION,
                                    llm=lambda ctx: '{"generalizable": false}')
        self.assertIsNone(entry)
        self.assertEqual(cl.load_learnings(), [])

    def test_llm_garbage_falls_back_to_deterministic(self):
        entry = cl.propose_learning("stall_postmortem", "SPEC-L", FRICTION,
                                    llm=lambda ctx: "I cannot answer %s")
        self.assertIsNotNone(entry)  # deterministic path extracted signals
        self.assertIn("postmortem", entry["proposed_rule"].lower())

    def test_llm_json_with_prose_parsed_tolerantly(self):
        reply = ('Here is my analysis:\n'
                 '{"generalizable": true, "title": "T", "rationale": "R", '
                 '"proposed_rule": "- **T:** Unique tolerance probe rule for '
                 'zzorbing the flange."}\nDone.')
        entry = cl.propose_learning("spec_finish", "SPEC-L", FRICTION,
                                    llm=lambda ctx: reply)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["title"], "T")

    def test_disabled_llm_env_never_calls_network(self):
        # CR_LEARNINGS_DISABLE_LLM=1 is set by setUp; a bogus endpoint must
        # not matter and must not raise.
        os.environ["CR_LEARNINGS_ENDPOINT"] = "http://127.0.0.1:1"
        entry = cl.propose_learning("stall_postmortem", "SPEC-L", FRICTION)
        self.assertIsNotNone(entry)


class TestApplyLearning(_TempHermesEnv):

    def _propose(self):
        return cl.propose_learning("stall_postmortem", "SPEC-HK-012", FRICTION)

    def test_apply_inserts_under_pitfalls_before_next_heading(self):
        entry = self._propose()
        applied = cl.apply_learning(entry["id"])
        self.assertIsNotNone(applied)
        self.assertEqual(applied["status"], "applied")
        self.assertIn("applied_at", applied)
        text = (self.skills / "SKILL.md").read_text(encoding="utf-8")
        heading_idx = text.index("## Code Generation Pitfalls")
        rule_idx = text.index(applied["proposed_rule"].splitlines()[0])
        next_idx = text.index("## Next Section")
        self.assertLess(heading_idx, rule_idx)
        self.assertLess(rule_idx, next_idx)
        # Pre-existing rule and later sections preserved.
        self.assertIn("Do the thing that already exists.", text)
        self.assertIn("body text", text)

    def test_apply_appends_section_when_heading_absent(self):
        (self.skills / "SKILL.md").write_text("# Bare Skill\n\nintro\n",
                                              encoding="utf-8")
        entry = self._propose()
        applied = cl.apply_learning(entry["id"])
        text = (self.skills / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("## Code Generation Pitfalls & Strict Contracts", text)
        self.assertIn(applied["proposed_rule"].splitlines()[0], text)
        self.assertIn("intro", text)

    def test_apply_unknown_or_resolved_returns_none(self):
        entry = self._propose()
        self.assertIsNone(cl.apply_learning("learn-99999999-999"))
        self.assertIsNotNone(cl.apply_learning(entry["id"]))
        # Second apply must be a no-op.
        self.assertIsNone(cl.apply_learning(entry["id"]))

    def test_apply_marks_store_entry(self):
        entry = self._propose()
        cl.apply_learning(entry["id"])
        stored = cl.find_learning(entry["id"])
        self.assertEqual(stored["status"], "applied")
        self.assertEqual(stored["applied_skill_path"],
                         str(self.skills / "SKILL.md"))


class TestDismissLearning(_TempHermesEnv):

    def test_dismiss_marks_entry(self):
        entry = cl.propose_learning("stall_postmortem", "SPEC-HK-012", FRICTION)
        dismissed = cl.dismiss_learning(entry["id"])
        self.assertIsNotNone(dismissed)
        self.assertEqual(dismissed["status"], "dismissed")
        self.assertIn("dismissed_at", dismissed)
        self.assertEqual(cl.pending_learnings(), [])

    def test_dismiss_unknown_returns_none(self):
        self.assertIsNone(cl.dismiss_learning("learn-nope"))


class TestCli(_TempHermesEnv):

    def _run(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cl.main(argv)
        return code, buf.getvalue()

    def test_cli_propose_list_dismiss_flow(self):
        code, out = self._run(["propose", "--source", "stall_postmortem",
                               "--spec", "SPEC-HK-012",
                               "--context", FRICTION])
        self.assertEqual(code, 0)
        entry = json.loads(out)
        code, out = self._run(["list"])
        self.assertEqual(code, 0)
        self.assertIn(entry["id"], out)
        code, out = self._run(["dismiss", entry["id"]])
        self.assertEqual(code, 0)
        code, out = self._run(["list"])
        self.assertNotIn(entry["id"], out)

    def test_cli_apply_flow(self):
        entry = cl.propose_learning("stall_postmortem", "SPEC-HK-012", FRICTION)
        code, out = self._run(["apply", entry["id"]])
        self.assertEqual(code, 0)
        self.assertIn("Applied", out)

    def test_cli_apply_unknown_id_exits_1(self):
        code, _ = self._run(["apply", "learn-00000000-001"])
        self.assertEqual(code, 1)


class TestRunnerHooks(_TempHermesEnv):
    """cr_runner.py pause / recovery transitions invoke the store."""

    def setUp(self):
        super().setUp()
        self.runner = _load_script("cr_runner")
        self.runner.LOCK_FILE = self.tmp / "runner_paused"
        self.runner.GOVERNOR_LOCK = self.tmp / "governor_paused"
        self.runner.STATE_FILE = self.tmp / "cr_runner_state.json"
        self.runner.LOG_FILE = self.tmp / "cr_runner.log"
        self._orig_telegram = self.runner.send_telegram
        self.runner.send_telegram = lambda msg: None

    def tearDown(self):
        self.runner.send_telegram = self._orig_telegram
        super().tearDown()

    def test_safe_wrapper_writes_candidate(self):
        entry = self.runner._propose_learning_safe(
            "stall_postmortem", "SPEC-HOOK-1", FRICTION)
        self.assertIsNotNone(entry)
        self.assertEqual(len(cl.load_learnings()), 1)

    def test_safe_wrapper_swallows_exceptions(self):
        broken = type("M", (), {"propose_learning":
                                staticmethod(lambda *a, **k:
                                             (_ for _ in ()).throw(
                                                 RuntimeError("boom")))})
        orig = self.runner.cr_learnings
        self.runner.cr_learnings = broken
        try:
            self.assertIsNone(self.runner._propose_learning_safe(
                "stall_postmortem", "SPEC-X", FRICTION))
        finally:
            self.runner.cr_learnings = orig

    def test_safe_wrapper_noop_when_module_missing(self):
        orig = self.runner.cr_learnings
        self.runner.cr_learnings = None
        try:
            self.assertIsNone(self.runner._propose_learning_safe(
                "stall_postmortem", "SPEC-X", FRICTION))
        finally:
            self.runner.cr_learnings = orig

    def test_hard_pause_proposes_postmortem(self):
        res = {"status": "PHASE_FAILED", "spec": "SPEC-STALL-9",
               "task_id": "TASK-X-9", "workspace": str(self.tmp)}
        prev = {"remediation_tried": "summon_jagular,cr_diagnose"}
        result = self.runner._autonomous_diagnose_and_remediate(res, 4, prev)
        self.assertEqual(result, "paused")
        self.assertTrue(self.runner.LOCK_FILE.exists())
        entries = cl.load_learnings()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["source"], "stall_postmortem")
        self.assertEqual(entries[0]["spec_id"], "SPEC-STALL-9")

    def test_recovery_transition_proposes_postmortem(self):
        self.runner.STATE_FILE.write_text(json.dumps({
            "stall_count": 3, "last_status": "PHASE_FAILED",
            "last_spec": "SPEC-RECOVER-1", "remediation_tried": "cr_diagnose",
        }), encoding="utf-8")
        stall = self.runner._update_runner_state(
            {"status": "PHASE_EXECUTED", "spec": "SPEC-RECOVER-1"})
        self.assertEqual(stall, 0)
        entries = cl.load_learnings()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["source"], "stall_postmortem")
        self.assertIn("recovered", entries[0]["rationale"].lower())

    def test_recovery_without_prior_stall_proposes_nothing(self):
        self.runner.STATE_FILE.write_text(json.dumps(
            {"stall_count": 0, "last_status": "PHASE_EXECUTED",
             "last_spec": "SPEC-CALM"}), encoding="utf-8")
        self.runner._update_runner_state(
            {"status": "PHASE_EXECUTED", "spec": "SPEC-CALM"})
        self.assertEqual(cl.load_learnings(), [])


class TestGovernorReflect(_TempHermesEnv):

    def setUp(self):
        super().setUp()
        self.gov = _load_script("cr_governor")
        self.board = self.tmp / "Kanban-Spec-Queue.md"
        self.board.write_text(
            "# Spec Queue\n\n"
            "## 🚧 Running\n\n"
            "- [ ] **[SPEC-REFLECT-1]** Feature X | friction: timeout crash "
            "loop on engine swap missing dependency\n\n",
            encoding="utf-8")
        self._saved_board = os.environ.get("HERMES_BOARD")
        os.environ["HERMES_BOARD"] = str(self.board)

    def tearDown(self):
        if self._saved_board is None:
            os.environ.pop("HERMES_BOARD", None)
        else:
            os.environ["HERMES_BOARD"] = self._saved_board
        super().tearDown()

    def test_reflect_proposes_candidate_from_board_context(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = self.gov.main(["reflect", "--spec", "SPEC-REFLECT-1"])
        self.assertEqual(code, 0)
        entry = json.loads(buf.getvalue())
        self.assertEqual(entry["spec_id"], "SPEC-REFLECT-1")
        self.assertEqual(entry["source"], "spec_finish")
        self.assertEqual(len(cl.load_learnings()), 1)

    def test_reflect_unknown_spec_records_nothing(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = self.gov.main(["reflect", "--spec", "SPEC-NOSUCH"])
        self.assertEqual(code, 0)
        self.assertIn("No novel", buf.getvalue())
        self.assertEqual(cl.load_learnings(), [])

    def test_reflect_context_includes_runner_state(self):
        (self.tmp / "cr_runner_state.json").write_text(json.dumps(
            {"stall_count": 5, "last_status": "PHASE_FAILED"}),
            encoding="utf-8")
        ctx = self.gov.collect_spec_reflection_context("SPEC-REFLECT-1")
        self.assertIn("runner_state", ctx)
        self.assertIn("PHASE_FAILED", ctx)


if __name__ == "__main__":
    unittest.main()
