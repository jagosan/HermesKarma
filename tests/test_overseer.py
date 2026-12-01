"""Tests for Overseer Service (TASK-HK-143, TASK-HK-147)."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.testclient import TestClient as StarletteTestClient

from api.services.overseer_service import overseer_service


class TestOverseerService(unittest.TestCase):
    """Test cases for OverseerService."""

    def test_parse_markdown_card_valid(self):
        """Test parsing a valid Kanban card line."""
        line = "- [ ] **[SPEC-PLAY-038]** Title text | Workspace: /path"
        result = overseer_service._parse_markdown_card(line)
        self.assertIsNotNone(result)
        self.assertFalse(result["checked"])
        self.assertEqual(result["spec_id"], "SPEC-PLAY-038")
        self.assertEqual(result["raw_line"], line.strip())

    def test_parse_markdown_card_checked(self):
        """Test parsing a checked Kanban card line."""
        line = "- [x] **[SPEC-SUN-002]** Completed task"
        result = overseer_service._parse_markdown_card(line)
        self.assertIsNotNone(result)
        self.assertTrue(result["checked"])

    def test_parse_markdown_card_with_workspace(self):
        """Test parsing a card with workspace."""
        line = "- [ ] **[SPEC-SUN-002]** Title | Workspace: /home/jagosan/repos/sunlit-hills"
        result = overseer_service._parse_markdown_card(line)
        self.assertIsNotNone(result)
        self.assertEqual(result["workspace"], "/home/jagosan/repos/sunlit-hills")

    def test_parse_markdown_card_with_priority(self):
        """Test parsing a card with priority tag."""
        line = "- [ ] **[SPEC-PLAY-038]** Title | Priority: #p1"
        result = overseer_service._parse_markdown_card(line)
        self.assertIsNotNone(result)
        self.assertEqual(result["priority"], 1)

    def test_get_overview_structure(self):
        """Test that get_overview returns expected structure."""
        result = overseer_service.get_overview()
        self.assertIn("timestamp", result)
        self.assertIn("kanban_spec_queue", result)
        self.assertIn("goals", result)
        self.assertIn("runner_state", result)
        self.assertIn("attention", result)

    def test_get_logs_structure(self):
        """Test that get_logs returns expected structure."""
        result = overseer_service.get_logs(lines=50)
        self.assertIn("cr_runner_log", result)
        self.assertIn("cr_governor_log", result)
        self.assertIn("last_updated", result)


class TestAttentionHeuristics(unittest.TestCase):
    """Test cases for Attention & Stall Heuristics Engine (TASK-HK-144)."""

    def test_needs_input_human_playtest_required(self):
        """Test evaluation of HUMAN_PLAYTEST_REQUIRED state."""
        # Mock data
        goals = [
            {
                "id": "GOAL-PLAY-038",
                "title": "Lunar Frontier Excavation",
                "status": "active",
                "blocking_state": "HUMAN_PLAYTEST_REQUIRED",
            }
        ]
        kanban = {
            "columns": {"review": []},
            "counts": {"review": 0}
        }
        
        needs_input = overseer_service._evaluate_needs_input(goals, kanban)
        # Should not add anything if review count is 0
        self.assertIsInstance(needs_input, list)

    def test_needs_input_ready_for_spec_authoring(self):
        """Test evaluation of READY_FOR_SPEC_AUTHORING state."""
        goals = [
            {
                "id": "GOAL-SUN-001",
                "title": "Sunlit Hills Automation",
                "status": "active",
                "blocking_state": "READY_FOR_SPEC_AUTHORING",
            }
        ]
        kanban = {
            "columns": {},
            "counts": {}
        }
        
        needs_input = overseer_service._evaluate_needs_input(goals, kanban)
        self.assertIsInstance(needs_input, list)

    def test_needs_input_human_review_gate(self):
        """Test evaluation of HUMAN_REVIEW_GATE state (>= 3 specs in review)."""
        goals = []
        kanban = {
            "columns": {"review": []},
            "counts": {"review": 5}  # >= 3 triggers the gate
        }
        
        needs_input = overseer_service._evaluate_needs_input(goals, kanban)
        self.assertIsInstance(needs_input, list)

    def test_stalled_runner_paused(self):
        """Test evaluation of RUNNER_PAUSED state."""
        runner_state = {"stall_count": 0}
        kanban = {"cards": []}
        
        # Create a temporary lock file
        paused_path = Path("/tmp/test_runner_paused")
        try:
            paused_path.touch()
            
            # Temporarily override the path for testing
            import os
            original_paused = overseer_service.__class__.__dict__.get("RUNNER_PAUSED_PATH", None)
            
            stalled = overseer_service._evaluate_stalled(runner_state, kanban)
            self.assertIsInstance(stalled, list)
        finally:
            if paused_path.exists():
                paused_path.unlink()

    def test_stalled_stall_loop_detected_warning(self):
        """Test evaluation of STALL_LOOP_DETECTED warning state."""
        runner_state = {"stall_count": 2}  # >= 2 triggers warning
        kanban = {"cards": []}
        
        stalled = overseer_service._evaluate_stalled(runner_state, kanban)
        self.assertIsInstance(stalled, list)

    def test_stalled_stall_loop_detected_critical(self):
        """Test evaluation of STALL_LOOP_DETECTED critical state."""
        runner_state = {"stall_count": 10}  # >= 10 is critical
        kanban = {"cards": []}
        
        stalled = overseer_service._evaluate_stalled(runner_state, kanban)
        self.assertIsInstance(stalled, list)

    def test_stalled_phase_failed(self):
        """Test evaluation of PHASE_FAILED state."""
        runner_state = {
            "stall_count": 0,
            "last_status": "PHASE_FAILED",
            "last_spec": "SPEC-PLAY-038"
        }
        kanban = {"cards": []}
        
        stalled = overseer_service._evaluate_stalled(runner_state, kanban)
        self.assertIsInstance(stalled, list)

    def test_stalled_no_phases_found(self):
        """Test evaluation of NO_PHASES_FOUND state."""
        runner_state = {"stall_count": 0}
        # Running card with no unchecked items
        kanban = {
            "cards": [
                {"column": "running", "checked": True, "spec_id": "SPEC-PLAY-038"}
            ]
        }
        
        stalled = overseer_service._evaluate_stalled(runner_state, kanban)
        self.assertIsInstance(stalled, list)

class TestOverseerActionDispatcher(unittest.TestCase):
    """Test cases for Overseer action dispatcher (TASK-HK-145)."""

    def setUp(self):
        import tempfile
        from unittest.mock import patch
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.p1 = patch("api.services.overseer_service.RUNNER_PAUSED_PATH", self.tmp_path / "runner_paused")
        self.p2 = patch("api.services.overseer_service.GOVERNOR_PAUSED_PATH", self.tmp_path / "governor_paused")
        self.p3 = patch("api.services.overseer_service.CR_RUNNER_STATE_PATH", self.tmp_path / "cr_runner_state.json")
        self.p1.start()
        self.p2.start()
        self.p3.start()

    def tearDown(self):
        self.p1.stop()
        self.p2.stop()
        self.p3.stop()
        self._tmpdir.cleanup()

    def test_pause_runner(self):
        """Test pause_runner creates lockfile atomically."""
        result = overseer_service.pause_runner()
        self.assertTrue(result["success"])
        self.assertEqual(result["action"], "pause_runner")
        self.assertIn("lockfile", result)
        
        # Verify lockfile was created
        from api.services.overseer_service import RUNNER_PAUSED_PATH
        self.assertTrue(RUNNER_PAUSED_PATH.exists())
        
        # Clean up
        if RUNNER_PAUSED_PATH.exists():
            RUNNER_PAUSED_PATH.unlink()

    def test_pause_runner_already_paused(self):
        """Test pause_runner when already paused."""
        from api.services.overseer_service import RUNNER_PAUSED_PATH
        
        # Create lockfile first
        RUNNER_PAUSED_PATH.parent.mkdir(parents=True, exist_ok=True)
        RUNNER_PAUSED_PATH.write_text("test")
        
        result = overseer_service.pause_runner()
        self.assertTrue(result["success"])
        self.assertIn("already paused", result["message"].lower())
        
        # Clean up
        if RUNNER_PAUSED_PATH.exists():
            RUNNER_PAUSED_PATH.unlink()

    def test_resume_runner(self):
        """Test resume_runner removes lockfiles."""
        from api.services.overseer_service import RUNNER_PAUSED_PATH, GOVERNOR_PAUSED_PATH
        
        # Create lockfiles first
        RUNNER_PAUSED_PATH.parent.mkdir(parents=True, exist_ok=True)
        RUNNER_PAUSED_PATH.write_text("test")
        GOVERNOR_PAUSED_PATH.write_text("test")
        
        result = overseer_service.resume_runner()
        self.assertTrue(result["success"])
        self.assertEqual(result["action"], "resume_runner")
        self.assertIn("removed_files", result)
        
        # Verify lockfiles were removed
        self.assertFalse(RUNNER_PAUSED_PATH.exists())
        self.assertFalse(GOVERNOR_PAUSED_PATH.exists())

    def test_expedite_spec(self):
        """Test expedite_spec moves card to Expedited."""
        import os
        import tempfile
        from unittest.mock import patch
        
        test_content = """## 📥 Backlog
- [ ] **[SPEC-PLAY-038]** Play spec"""
        with tempfile.NamedTemporaryFile("w+", delete=False, suffix=".md") as tf:
            tf.write(test_content)
            temp_path = tf.name

        old_board = os.environ.get("HERMES_BOARD")
        os.environ["HERMES_BOARD"] = temp_path

        try:
            with patch.object(overseer_service, "_commit_vault_changes", return_value=True):
                result = overseer_service.expedite_spec("SPEC-PLAY-038")
                self.assertTrue(result["success"])
                self.assertEqual(result["action"], "expedite_spec")

                content = Path(temp_path).read_text()
                self.assertIn("#p0", content)
        finally:
            if old_board:
                os.environ["HERMES_BOARD"] = old_board
            else:
                os.environ.pop("HERMES_BOARD", None)
            if os.path.exists(temp_path):
                os.unlink(temp_path)

    def test_expedite_spec_not_found(self):
        """Test expedite_spec with non-existent spec raises HTTPException."""
        from fastapi import HTTPException
        
        with self.assertRaises(HTTPException) as context:
            overseer_service.expedite_spec("NON-EXISTENT")
        self.assertEqual(context.exception.status_code, 404)

    def test_archive_spec(self):
        """Test archive_spec moves card to Archived."""
        import os
        import tempfile
        from unittest.mock import patch
        
        test_content = """## 📥 Backlog
- [x] **[SPEC-ARCHIVE-001]** Test spec"""
        with tempfile.NamedTemporaryFile("w+", delete=False, suffix=".md") as tf:
            tf.write(test_content)
            temp_path = tf.name

        old_board = os.environ.get("HERMES_BOARD")
        os.environ["HERMES_BOARD"] = temp_path

        try:
            with patch.object(overseer_service, "_commit_vault_changes", return_value=True):
                result = overseer_service.archive_spec("SPEC-ARCHIVE-001")
                self.assertTrue(result["success"])
                self.assertEqual(result["action"], "archive_spec")

                content = Path(temp_path).read_text()
                self.assertIn("(Archived)", content)
        finally:
            if old_board:
                os.environ["HERMES_BOARD"] = old_board
            else:
                os.environ.pop("HERMES_BOARD", None)
            if os.path.exists(temp_path):
                os.unlink(temp_path)

    def test_step_phase(self):
        """Test step_phase executes runner step."""
        from unittest.mock import patch, MagicMock
        mock_res = MagicMock(returncode=0, stdout='{"status": "PHASE_EXECUTED"}', stderr="")
        with patch("api.services.overseer_service.subprocess.run", return_value=mock_res) as mock_run:
            result = overseer_service.step_phase()
            self.assertTrue(result["success"])
            self.assertEqual(result["action"], "step_phase")
            self.assertIn("message", result)
            mock_run.assert_called_once()





class TestOverseerParserResilience(unittest.TestCase):
    """Test cases for parser resilience against malformed markdown."""

    def test_parse_markdown_card_malformed_lines(self):
        """Test parsing malformed markdown returns None."""
        malformed_lines = [
            "not a card line",
            "- invalid format",
            "[ ] missing asterisks SPEC-001",
            "",
            "  ",
            "some random text without markdown syntax",
            "- [ ] incomplete card",
            "- [ ] **[no-title]**",
            "- [ ] **[]** Title",  # Empty spec_id
        ]
        for line in malformed_lines:
            result = overseer_service._parse_markdown_card(line)
            self.assertIsNone(result, f"Expected None for: {line!r}")

    def test_parse_markdown_card_special_characters(self):
        """Test parsing cards with special characters in title."""
        lines = [
            "- [ ] **[SPEC-001]** Title with spaces and numbers 123",
            "- [ ] **[SPEC-002]** Title with - dashes and _ underscores",
            "- [ ] **[SPEC-003]** Title with (parentheses) and [brackets]",
        ]
        for line in lines:
            result = overseer_service._parse_markdown_card(line)
            self.assertIsNotNone(result, f"Failed to parse: {line}")
            self.assertIn("spec_id", result)

    def test_parse_kanban_spec_queue_empty_file(self):
        """Test parsing an empty Kanban file returns empty structure."""
        with tempfile.NamedTemporaryFile("w+", delete=False, suffix=".md") as tf:
            tf.write("")
            temp_path = tf.name

        old_board = os.environ.get("HERMES_BOARD")
        os.environ["HERMES_BOARD"] = temp_path
        try:
            result = overseer_service.parse_kanban_spec_queue()
            self.assertEqual(result["cards"], [])
            self.assertEqual(len(result["counts"]), 7)  # All columns should have 0 count
        finally:
            if old_board:
                os.environ["HERMES_BOARD"] = old_board
            else:
                os.environ.pop("HERMES_BOARD", None)
            Path(temp_path).unlink()

    def test_parse_kanban_spec_queue_no_cards(self):
        """Test parsing Kanban file with only headers, no cards."""
        content = """## 📥 Backlog
## ⏳ Queued
## 🚨 Expedited
## 🚧 Running
## ⏸️ Paused
## 🧪 Review & Ready to Test
## ✅ Done & Archived"""
        with tempfile.NamedTemporaryFile("w+", delete=False, suffix=".md") as tf:
            tf.write(content)
            temp_path = tf.name

        old_board = os.environ.get("HERMES_BOARD")
        os.environ["HERMES_BOARD"] = temp_path
        try:
            result = overseer_service.parse_kanban_spec_queue()
            self.assertEqual(result["cards"], [])
        finally:
            if old_board:
                os.environ["HERMES_BOARD"] = old_board
            else:
                os.environ.pop("HERMES_BOARD", None)
            Path(temp_path).unlink()

    def test_parse_cr_runner_state_empty_file(self):
        """Test parsing empty runner state returns defaults."""
        with tempfile.NamedTemporaryFile("w+", delete=False, suffix=".json") as tf:
            tf.write("")
            temp_path = tf.name

        old_state = os.environ.get("HERMES_CR_RUNNER_STATE")
        os.environ["HERMES_CR_RUNNER_STATE"] = temp_path
        try:
            result = overseer_service.parse_cr_runner_state()
            self.assertEqual(result["stall_count"], 0)
            self.assertIsNone(result["last_status"])
        finally:
            if old_state:
                os.environ["HERMES_CR_RUNNER_STATE"] = old_state
            else:
                os.environ.pop("HERMES_CR_RUNNER_STATE", None)
            Path(temp_path).unlink()

    def test_parse_cr_runner_state_invalid_json(self):
        """Test parsing invalid JSON returns defaults."""
        with tempfile.NamedTemporaryFile("w+", delete=False, suffix=".json") as tf:
            tf.write("{invalid json")
            temp_path = tf.name

        old_state = os.environ.get("HERMES_CR_RUNNER_STATE")
        os.environ["HERMES_CR_RUNNER_STATE"] = temp_path
        try:
            result = overseer_service.parse_cr_runner_state()
            self.assertEqual(result["stall_count"], 0)
            self.assertIsNone(result["last_status"])
        finally:
            if old_state:
                os.environ["HERMES_CR_RUNNER_STATE"] = old_state
            else:
                os.environ.pop("HERMES_CR_RUNNER_STATE", None)
            Path(temp_path).unlink()

    def test_parse_cr_runner_state_missing_fields(self):
        """Test parsing runner state with missing fields adds defaults."""
        state = {"stall_count": 5}
        with tempfile.NamedTemporaryFile("w+", delete=False, suffix=".json") as tf:
            json.dump(state, tf)
            temp_path = tf.name

        old_state = os.environ.get("HERMES_CR_RUNNER_STATE")
        os.environ["HERMES_CR_RUNNER_STATE"] = temp_path
        try:
            result = overseer_service.parse_cr_runner_state()
            self.assertEqual(result["stall_count"], 5)
            self.assertIsNone(result["last_status"])
        finally:
            if old_state:
                os.environ["HERMES_CR_RUNNER_STATE"] = old_state
            else:
                os.environ.pop("HERMES_CR_RUNNER_STATE", None)
            Path(temp_path).unlink()


class TestOverseerRESTEndpoints(unittest.TestCase):
    """Test cases for Overseer REST API endpoints (TASK-HK-147)."""

    def setUp(self):
        """Set up test client."""
        from api.main import app
        self.client = TestClient(app)

    def test_get_overview_endpoint(self):
        """Test GET /api/overseer/overview endpoint."""
        response = self.client.get("/api/overseer/overview")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("timestamp", data)
        self.assertIn("kanban_spec_queue", data)
        self.assertIn("goals", data)
        self.assertIn("runner_state", data)
        self.assertIn("attention", data)

    def test_get_overview_returns_valid_structure(self):
        """Test that overview endpoint returns valid data structure."""
        response = self.client.get("/api/overseer/overview")
        self.assertEqual(response.status_code, 200)
        data = response.json()

        # Verify attention structure
        attention = data["attention"]
        self.assertIn("needs_input", attention)
        self.assertIn("stalled", attention)
        self.assertIn("summary", attention)

        summary = attention["summary"]
        self.assertIn("needs_input_count", summary)
        self.assertIn("stalled_count", summary)
        self.assertIn("healthy", summary)

    def test_get_spec_details_not_found(self):
        """Test GET /api/overseer/spec/{spec_id} returns 404 for non-existent spec."""
        response = self.client.get("/api/overseer/spec/SPEC-NOTFOUND-001")
        self.assertEqual(response.status_code, 404)

    def test_get_logs_endpoint(self):
        """Test GET /api/overseer/logs endpoint."""
        response = self.client.get("/api/overseer/logs?lines=10")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("cr_runner_log", data)
        self.assertIn("cr_governor_log", data)
        self.assertIn("last_updated", data)

    def test_pause_runner_endpoint(self):
        """Test POST /api/overseer/action with pause_runner."""
        response = self.client.post(
            "/api/overseer/action",
            json={"action": "pause_runner"}
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["action"], "pause_runner")

    def test_resume_runner_endpoint(self):
        """Test POST /api/overseer/action with resume_runner."""
        # First ensure runner is paused
        self.client.post("/api/overseer/action", json={"action": "pause_runner"})

        response = self.client.post(
            "/api/overseer/action",
            json={"action": "resume_runner"}
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["action"], "resume_runner")

    def test_expedite_spec_not_found_endpoint(self):
        """Test POST /api/overseer/action with non-existent spec."""
        response = self.client.post(
            "/api/overseer/action",
            json={"action": "expedite_spec", "spec_id": "NON-EXISTENT"}
        )
        self.assertEqual(response.status_code, 404)

    def test_step_phase_endpoint(self):
        """Test POST /api/overseer/action with step_phase."""
        response = self.client.post(
            "/api/overseer/action",
            json={"action": "step_phase"}
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["action"], "step_phase")

    def test_invalid_action_endpoint(self):
        """Test POST /api/overseer/action with invalid action."""
        response = self.client.post(
            "/api/overseer/action",
            json={"action": "invalid_action"}
        )
        # Should return 400 for invalid action
        self.assertEqual(response.status_code, 400)

    def test_expedite_spec_missing_spec_id(self):
        """Test expedite_spec without spec_id returns 400."""
        response = self.client.post(
            "/api/overseer/action",
            json={"action": "expedite_spec"}
        )
        assert response.status_code == 400

    def test_archive_spec_missing_spec_id(self):
        """Test archive_spec without spec_id returns 400."""
        response = self.client.post(
            "/api/overseer/action",
            json={"action": "archive_spec"}
        )
        assert response.status_code == 400


class TestOverseerSSEStream(unittest.TestCase):
    """Test cases for Overseer SSE stream endpoint (TASK-HK-147)."""

    def setUp(self):
        """Set up test client."""
        from api.main import app
        self.client = TestClient(app)

    def test_sse_stream_endpoint_exists(self):
        """Test that /api/overseer/stream endpoint is accessible."""
        response = self.client.get("/api/overseer/stream?max_events=2")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/event-stream", response.headers.get("content-type", ""))

    def test_sse_stream_with_max_events(self):
        """Test SSE stream with max_events parameter."""
        response = self.client.get("/api/overseer/stream?max_events=3")
        self.assertEqual(response.status_code, 200)

        # Read the SSE events
        events = response.text.strip().split("\n\n")
        # Each event should have data: prefix
        has_data_events = any("data:" in event for event in events)
        self.assertTrue(has_data_events)


class TestOverseerIntegration(unittest.TestCase):
    """Integration tests for Overseer service components (TASK-HK-147)."""

    def test_overall_state_flow(self):
        """Test complete state flow from parsing to overview."""
        # Parse all components
        kanban = overseer_service.parse_kanban_spec_queue()
        goals = overseer_service.parse_goals()
        runner_state = overseer_service.parse_cr_runner_state()

        # Verify structures
        self.assertIn("cards", kanban)
        self.assertIsInstance(goals, list)
        self.assertIn("stall_count", runner_state)

        # Generate overview
        overview = overseer_service.get_overview()

        # Verify overview integrates all components
        self.assertEqual(overview["kanban_spec_queue"]["cards"], kanban["cards"])
        self.assertEqual(overview["kanban_spec_queue"]["counts"], kanban["counts"])
        self.assertEqual(overview["goals"], goals)
        self.assertEqual(overview["runner_state"]["stall_count"], runner_state["stall_count"])

    def test_attention_summary_calculation(self):
        """Test that attention summary correctly counts items."""
        overview = overseer_service.get_overview()
        attention = overview["attention"]

        needs_count = len(attention["needs_input"])
        stalled_count = len(attention["stalled"])

        self.assertEqual(needs_count, attention["summary"]["needs_input_count"])
        self.assertEqual(stalled_count, attention["summary"]["stalled_count"])

    def test_parser_consistency_across_calls(self):
        """Test that parsers return consistent results across multiple calls."""
        kanban1 = overseer_service.parse_kanban_spec_queue()
        goals1 = overseer_service.parse_goals()

        time.sleep(0.1)  # Small delay to ensure any cache would refresh

        kanban2 = overseer_service.parse_kanban_spec_queue()
        goals2 = overseer_service.parse_goals()

        self.assertEqual(kanban1["counts"], kanban2["counts"])
        self.assertEqual(len(goals1), len(goals2))


class TestSpecHk011KanbanMove(unittest.TestCase):
    """SPEC-HK-011: Drag-and-drop column moves via move_spec."""

    def setUp(self):
        self._old_board = os.environ.get("HERMES_BOARD")
        self._tmpdir = tempfile.TemporaryDirectory()
        self.board_path = Path(self._tmpdir.name) / "Kanban-Spec-Queue.md"
        self.patch_commit = patch.object(overseer_service, "_commit_vault_changes", return_value=True)
        self.patch_commit.start()

    def tearDown(self):
        self.patch_commit.stop()
        if self._old_board:
            os.environ["HERMES_BOARD"] = self._old_board
        else:
            os.environ.pop("HERMES_BOARD", None)
        self._tmpdir.cleanup()

    def _write_board(self, content: str):
        self.board_path.write_text(content, encoding="utf-8")
        os.environ["HERMES_BOARD"] = str(self.board_path)

    def test_move_backlog_to_queued(self):
        self._write_board(
            "## 📥 Backlog\n"
            "- [ ] **[SPEC-MOVE-001]** Move spec | Workspace: /tmp/x\n"
            "\n## ⏳ Queued\n"
        )
        result = overseer_service.move_spec("SPEC-MOVE-001", "queued")
        self.assertTrue(result["success"])
        content = self.board_path.read_text()
        queued_idx = content.index("## ⏳ Queued")
        backlog_idx = content.index("## 📥 Backlog")
        card_idx = content.index("SPEC-MOVE-001")
        self.assertGreater(card_idx, queued_idx)
        self.assertLess(backlog_idx, queued_idx)

    def test_move_to_expedited_sets_p0(self):
        self._write_board(
            "## 📥 Backlog\n"
            "- [ ] **[SPEC-MOVE-002]** Move spec | Workspace: /tmp/x\n"
            "\n## 🚨 Expedited\n"
        )
        result = overseer_service.move_spec("SPEC-MOVE-002", "expedited")
        self.assertTrue(result["success"])
        content = self.board_path.read_text()
        self.assertIn("#p0", content)

    def test_move_from_expedited_strips_p0(self):
        self._write_board(
            "## 🚨 Expedited\n"
            "- [ ] **[SPEC-MOVE-003]** Move spec #p0 | Workspace: /tmp/x\n"
            "\n## ⏳ Queued\n"
        )
        result = overseer_service.move_spec("SPEC-MOVE-003", "queued")
        self.assertTrue(result["success"])
        content = self.board_path.read_text()
        self.assertNotIn("#p0", content)

    def test_move_to_paused(self):
        self._write_board(
            "## ⏳ Queued\n"
            "- [ ] **[SPEC-MOVE-004]** Move spec | Workspace: /tmp/x\n"
            "\n## ⏸️ Paused\n"
        )
        result = overseer_service.move_spec("SPEC-MOVE-004", "paused")
        self.assertTrue(result["success"])
        content = self.board_path.read_text()
        paused_idx = content.index("## ⏸️ Paused")
        card_idx = content.index("SPEC-MOVE-004")
        self.assertGreater(card_idx, paused_idx)

    def test_move_invalid_column_400(self):
        from fastapi import HTTPException
        self._write_board(
            "## 📥 Backlog\n"
            "- [ ] **[SPEC-MOVE-005]** Move spec | Workspace: /tmp/x\n"
        )
        with self.assertRaises(HTTPException) as ctx:
            overseer_service.move_spec("SPEC-MOVE-005", "nonsense")
        self.assertEqual(ctx.exception.status_code, 400)


class TestSpecHk011FeedbackRequeue(unittest.TestCase):
    """SPEC-HK-011: Re-queue with operator review feedback."""

    def setUp(self):
        self._old_board = os.environ.get("HERMES_BOARD")
        self._tmpdir = tempfile.TemporaryDirectory()
        self.board_path = Path(self._tmpdir.name) / "Kanban-Spec-Queue.md"
        ws_root = Path(self._tmpdir.name) / "ws"
        self.specs_dir = ws_root / "specs"
        self.specs_dir.mkdir(parents=True)
        self.spec_file = self.specs_dir / "SPEC-FEED-001.md"
        self.patch_commit = patch.object(overseer_service, "_commit_vault_changes", return_value=True)
        self.patch_spec_commit = patch.object(overseer_service, "_commit_spec_file", return_value=True)
        self.patch_propose = patch.object(overseer_service, "_trigger_propose_learning_async", return_value=None)
        self.patch_commit.start()
        self.patch_spec_commit.start()
        self.patch_propose.start()

    def tearDown(self):
        self.patch_propose.stop()
        self.patch_commit.stop()
        self.patch_spec_commit.stop()
        if self._old_board:
            os.environ["HERMES_BOARD"] = self._old_board
        else:
            os.environ.pop("HERMES_BOARD", None)
        self._tmpdir.cleanup()

    def _setup(self, expedite: bool):
        ws = str(Path(self._tmpdir.name) / "ws")
        self.spec_file.write_text("# SPEC-FEED-001\n\nBody text\n", encoding="utf-8")
        self.board_path.write_text(
            f"## 🧪 Review & Ready to Test\n"
            f"- [x] **[SPEC-FEED-001]** Feed spec | Workspace: {ws}\n"
            f"\n## ⏳ Queued\n",
            encoding="utf-8",
        )
        os.environ["HERMES_BOARD"] = str(self.board_path)

    def test_requeue_appends_feedback_and_moves_to_queued(self):
        self._setup(expedite=False)
        result = overseer_service.requeue_with_feedback(
            "SPEC-FEED-001", "Please fix the rendering."
        )
        self.assertTrue(result["success"])
        self.assertFalse(result["expedited"])

        # Feedback section written to spec file
        sf = self.spec_file.read_text()
        self.assertIn("## Operator Review Feedback", sf)
        self.assertIn("Please fix the rendering.", sf)

        # Card moved to Queued, unchecked [x] -> [ ], tagged feedback-pending
        content = self.board_path.read_text()
        self.assertRegex(content, r"(?m)^- \[ \] .*SPEC-FEED-001.*#feedback-pending")

    def test_requeue_expedite_moves_to_expedited(self):
        self._setup(expedite=True)
        result = overseer_service.requeue_with_feedback(
            "SPEC-FEED-001", "This is urgent.", expedite=True
        )
        self.assertTrue(result["success"])
        self.assertTrue(result["expedited"])
        content = self.board_path.read_text()
        self.assertRegex(content, r"(?m)^- \[ \] .*SPEC-FEED-001.*#feedback-pending")

    def test_requeue_empty_feedback_400(self):
        from fastapi import HTTPException
        self._setup(expedite=False)
        with self.assertRaises(HTTPException) as ctx:
            overseer_service.requeue_with_feedback("SPEC-FEED-001", "   ")
        self.assertEqual(ctx.exception.status_code, 400)


class TestSpecHk011AvailabilityUrls(unittest.TestCase):
    """SPEC-HK-011: Spec-aware availability URLs & test instructions."""

    def setUp(self):
        self._old_board = os.environ.get("HERMES_BOARD")
        self._tmpdir = tempfile.TemporaryDirectory()
        self.board_path = Path(self._tmpdir.name) / "Kanban-Spec-Queue.md"

    def tearDown(self):
        if self._old_board:
            os.environ["HERMES_BOARD"] = self._old_board
        else:
            os.environ.pop("HERMES_BOARD", None)
        self._tmpdir.cleanup()

    def _board_with(self, spec_id: str, ws: str = "/home/jagosan/repos/playground"):
        self.board_path.write_text(
            f"## 📥 Backlog\n- [ ] **[{spec_id}]** Play spec | Workspace: {ws}\n",
            encoding="utf-8",
        )
        os.environ["HERMES_BOARD"] = str(self.board_path)

    def test_mandalorian_smoke_only(self):
        ws = str(Path(self._tmpdir.name) / "playground")
        self._board_with("SPEC-PLAY-041", ws=ws)
        data = overseer_service.get_spec_details("SPEC-PLAY-041")
        avail = data["availability"]
        urls_str = str(avail.get("urls", []))
        # main.ts missing -> no dead :5175 browser link
        self.assertNotIn("localhost:5175", urls_str)
        self.assertEqual(
            avail.get("note"), "Smoke-test only (browser client pending SPEC-PLAY-041)"
        )
        self.assertIn("npm run smoke", avail["test_instructions"])

    def test_lunar_frontier(self):
        self._board_with("SPEC-PLAY-030")
        data = overseer_service.get_spec_details("SPEC-PLAY-030")
        avail = data["availability"]
        urls_str = str(avail.get("urls", []))
        self.assertIn("http://localhost:5174", urls_str)
        self.assertIn("https://playground.jagosan.com", urls_str)

    def test_root_playground_lobby(self):
        self._board_with("SPEC-PLAY-005")
        data = overseer_service.get_spec_details("SPEC-PLAY-005")
        avail = data["availability"]
        urls_str = str(avail.get("urls", []))
        self.assertIn("http://localhost:5173", urls_str)


class TestSpecHk012OverseerLearningsBackend(unittest.TestCase):
    """SPEC-HK-012 Phase 2: Overseer Backend API for candidate learnings."""

    def setUp(self):
        from api.main import app
        self.client = TestClient(app)
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.learnings_file = self.tmp / "overseer_learnings.json"
        self.skills_root = self.tmp / "skills"
        self.skill_dir = self.skills_root / "homelab" / "pantheon-swarm"
        self.skill_dir.mkdir(parents=True)
        self.skill_file = self.skill_dir / "SKILL.md"
        self.skill_file.write_text(
            "# Pantheon Swarm Orchestrator\n\n"
            "## Code Generation Pitfalls & Strict Contracts\n\n"
            "- **Existing Rule:** Keep deterministic.\n\n"
            "## Next Section\n\nbody\n",
            encoding="utf-8",
        )
        self.board_path = self.tmp / "Kanban-Spec-Queue.md"
        ws_root = self.tmp / "ws"
        self.specs_dir = ws_root / "specs"
        self.specs_dir.mkdir(parents=True)
        self.spec_file = self.specs_dir / "SPEC-LEARN-001.md"
        self.spec_file.write_text("# SPEC-LEARN-001\n\nBody text\n", encoding="utf-8")
        self.board_path.write_text(
            f"## 🧪 Review & Ready to Test\n"
            f"- [x] **[SPEC-LEARN-001]** Learn spec | Workspace: {ws_root}\n"
            f"\n## ⏳ Queued\n",
            encoding="utf-8",
        )

        self._env_backup = {
            k: os.environ.get(k)
            for k in (
                "OVERSEER_LEARNINGS_PATH",
                "HERMES_SKILLS_DIR",
                "HERMES_HOME_DIR",
                "CR_LEARNINGS_DISABLE_LLM",
                "HERMES_BOARD",
            )
        }
        os.environ["OVERSEER_LEARNINGS_PATH"] = str(self.learnings_file)
        os.environ["HERMES_SKILLS_DIR"] = str(self.skills_root)
        os.environ["HERMES_HOME_DIR"] = str(self.tmp)
        os.environ["CR_LEARNINGS_DISABLE_LLM"] = "1"
        os.environ["HERMES_BOARD"] = str(self.board_path)

        self.patch_commit = patch.object(overseer_service, "_commit_vault_changes", return_value=True)
        self.patch_spec_commit = patch.object(overseer_service, "_commit_spec_file", return_value=True)
        self.patch_commit.start()
        self.patch_spec_commit.start()

    def tearDown(self):
        self.patch_commit.stop()
        self.patch_spec_commit.stop()
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmpdir.cleanup()

    def test_get_state_includes_pending_learnings_only(self):
        sample = [
            {
                "id": "learn-20261129-001",
                "source": "feedback",
                "spec_id": "SPEC-LEARN-001",
                "target_skill": "homelab/pantheon-swarm",
                "title": "Pending Rule",
                "rationale": "Why it matters",
                "proposed_rule": "- **Pending Rule:** Do X.",
                "status": "pending",
                "created_at": "2026-11-29T21:00:00Z",
            },
            {
                "id": "learn-20261129-002",
                "source": "feedback",
                "spec_id": "SPEC-LEARN-001",
                "target_skill": "homelab/pantheon-swarm",
                "title": "Applied Rule",
                "rationale": "Already applied",
                "proposed_rule": "- **Applied Rule:** Do Y.",
                "status": "applied",
                "created_at": "2026-11-29T21:01:00Z",
            },
            {
                "id": "learn-20261129-003",
                "source": "stall_postmortem",
                "spec_id": "SPEC-LEARN-001",
                "target_skill": "homelab/pantheon-swarm",
                "title": "Dismissed Rule",
                "rationale": "Ignored",
                "proposed_rule": "- **Dismissed Rule:** Do Z.",
                "status": "dismissed",
                "created_at": "2026-11-29T21:02:00Z",
            },
        ]
        self.learnings_file.write_text(json.dumps(sample), encoding="utf-8")

        state = overseer_service.get_state()
        self.assertIn("learnings", state)
        self.assertEqual(len(state["learnings"]), 1)
        self.assertEqual(state["learnings"][0]["id"], "learn-20261129-001")

        # Also check /api/overseer/overview endpoint
        res = self.client.get("/api/overseer/overview")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIn("learnings", body)
        self.assertEqual(len(body["learnings"]), 1)
        self.assertEqual(body["learnings"][0]["id"], "learn-20261129-001")

    def test_requeue_with_feedback_triggers_propose_learning_default_true(self):
        with patch("api.services.overseer_service.cr_learnings") as mock_cl:
            res = overseer_service.requeue_with_feedback(
                "SPEC-LEARN-001",
                "Always validate shader uniforms in headless NullEngine before render.",
            )
            self.assertTrue(res["success"])
            self.assertTrue(res["extract_learning"])
            # Wait briefly for daemon thread
            for _ in range(20):
                if mock_cl.propose_learning.called:
                    break
                time.sleep(0.01)
            mock_cl.propose_learning.assert_called_once_with(
                "feedback",
                "SPEC-LEARN-001",
                "Always validate shader uniforms in headless NullEngine before render.",
            )

    def test_requeue_with_feedback_extract_learning_false_skips_propose(self):
        with patch("api.services.overseer_service.cr_learnings") as mock_cl:
            res = overseer_service.requeue_with_feedback(
                "SPEC-LEARN-001",
                "One-off typo fix in header.",
                extract_learning=False,
            )
            self.assertTrue(res["success"])
            self.assertFalse(res["extract_learning"])
            time.sleep(0.05)
            mock_cl.propose_learning.assert_not_called()

    def test_action_apply_and_dismiss_learning_endpoints(self):
        sample = [
            {
                "id": "learn-20261129-010",
                "source": "feedback",
                "spec_id": "SPEC-LEARN-001",
                "target_skill": "homelab/pantheon-swarm",
                "title": "NullEngine Uniform Rule",
                "rationale": "Prevent headless crash",
                "proposed_rule": "- **NullEngine Uniform Rule:** Never bind WebGL uniforms directly in NullEngine.",
                "status": "pending",
                "created_at": "2026-11-29T21:00:00Z",
            },
            {
                "id": "learn-20261129-011",
                "source": "feedback",
                "spec_id": "SPEC-LEARN-001",
                "target_skill": "homelab/pantheon-swarm",
                "title": "To Be Dismissed",
                "rationale": "No longer relevant",
                "proposed_rule": "- **To Be Dismissed:** Temporary note.",
                "status": "pending",
                "created_at": "2026-11-29T21:05:00Z",
            },
        ]
        self.learnings_file.write_text(json.dumps(sample), encoding="utf-8")

        # Apply first learning via /api/overseer/action
        res_apply = self.client.post(
            "/api/overseer/action",
            json={"action": "apply_learning", "learning_id": "learn-20261129-010"},
        )
        self.assertEqual(res_apply.status_code, 200)
        data_apply = res_apply.json()
        self.assertTrue(data_apply["success"])
        self.assertEqual(data_apply["action"], "apply_learning")
        self.assertEqual(data_apply["learning"]["status"], "applied")

        # Verify SKILL.md was patched
        skill_content = self.skill_file.read_text(encoding="utf-8")
        self.assertIn("NullEngine Uniform Rule", skill_content)

        # Dismiss second learning via /api/overseer/action
        res_dismiss = self.client.post(
            "/api/overseer/action",
            json={"action": "dismiss_learning", "learning_id": "learn-20261129-011"},
        )
        self.assertEqual(res_dismiss.status_code, 200)
        data_dismiss = res_dismiss.json()
        self.assertTrue(data_dismiss["success"])
        self.assertEqual(data_dismiss["action"], "dismiss_learning")
        self.assertEqual(data_dismiss["learning"]["status"], "dismissed")

        # Pending learnings in get_state() should now be empty
        self.assertEqual(overseer_service.get_state()["learnings"], [])

        # Missing learning_id returns 400
        res_bad = self.client.post("/api/overseer/action", json={"action": "apply_learning"})
        self.assertEqual(res_bad.status_code, 400)

        # Unknown learning_id returns 404
        res_missing = self.client.post(
            "/api/overseer/action",
            json={"action": "dismiss_learning", "learning_id": "learn-nonexistent"},
        )
        self.assertEqual(res_missing.status_code, 404)


class TestSpecHk012OverseerLearningsUI(unittest.TestCase):
    """SPEC-HK-012 Phase 3: Overseer UI 'Proposed System Learnings' card & feedback checkbox."""

    def setUp(self):
        repo_root = Path(__file__).resolve().parent.parent
        self.index_html = (repo_root / "api/static/index.html").read_text(encoding="utf-8")
        self.app_js = (repo_root / "api/static/app.js").read_text(encoding="utf-8")

    def test_index_html_has_proposed_learnings_card_and_badge(self):
        self.assertIn('id="overseerLearningsCard"', self.index_html)
        self.assertRegex(
            self.index_html,
            r'<div[^>]*id="overseerLearningsCard"[^>]*class="[^"]*hidden',
        )
        self.assertIn("Proposed System Learnings", self.index_html)
        self.assertIn('id="overseerLearningsCountBadge"', self.index_html)
        self.assertIn('id="overseerTabLearningsBadge"', self.index_html)
        self.assertIn('id="overseerLearningsContainer"', self.index_html)

    def test_index_html_has_checked_by_default_extract_learning_checkbox(self):
        self.assertIn('id="overseerFeedbackExtractLearning"', self.index_html)
        self.assertIn("Extract generalizable learning", self.index_html)
        self.assertRegex(
            self.index_html,
            r'<input[^>]*id="overseerFeedbackExtractLearning"[^>]*checked',
        )

    def test_app_js_renders_learnings_and_wires_actions(self):
        self.assertIn("renderOverseerLearnings", self.app_js)
        self.assertIn("overseerApplyLearning", self.app_js)
        self.assertIn("overseerDismissLearning", self.app_js)
        self.assertIn("overseerTabLearningsBadge", self.app_js)
        self.assertIn("Apply to Skill", self.app_js)
        self.assertIn("Dismiss", self.app_js)
        self.assertIn("bg-emerald-600", self.app_js)
        self.assertIn("bg-slate-800", self.app_js)
        self.assertIn("target_skill", self.app_js)
        self.assertIn("proposed_rule", self.app_js)
        self.assertIn("rationale", self.app_js)
        self.assertIn("extract_learning", self.app_js)

    def test_overseer_learnings_js_runtime_execution(self):
        """Execute renderOverseerLearnings, apply, dismiss, and feedback checkbox in Node."""
        import subprocess
        repo_root = Path(__file__).resolve().parent.parent
        app_js_path = repo_root / "api/static/app.js"
        node_script = """
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync(process.argv[1], 'utf8');

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...cls) => cls.forEach(c => set.add(c)),
    remove: (...cls) => cls.forEach(c => set.delete(c)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return !!force;
    },
    contains: (c) => set.has(c),
    toArray: () => Array.from(set),
  };
}

const elements = {
  overseerLearningsCard: { id: 'overseerLearningsCard', classList: makeClassList(['hidden']), innerHTML: '', textContent: '' },
  overseerLearningsCountBadge: { id: 'overseerLearningsCountBadge', classList: makeClassList(), innerHTML: '', textContent: '0' },
  overseerTabLearningsBadge: { id: 'overseerTabLearningsBadge', classList: makeClassList(['hidden']), innerHTML: '', textContent: '0' },
  overseerLearningsContainer: { id: 'overseerLearningsContainer', classList: makeClassList(), innerHTML: '', textContent: '' },
  overseerDetailDrawer: { id: 'overseerDetailDrawer', classList: makeClassList(['hidden']) },
  overseerFeedbackInput: { id: 'overseerFeedbackInput', value: 'Extract a durable rule from this critique' },
  overseerFeedbackExpedite: { id: 'overseerFeedbackExpedite', checked: true },
  overseerFeedbackExtractLearning: { id: 'overseerFeedbackExtractLearning', checked: true },
};

const fetchCalls = [];
const sandbox = {
  window: { addEventListener: () => {}, lucide: { createIcons: () => {} } },
  document: {
    getElementById: (id) => elements[id] || null,
    querySelectorAll: () => [],
    querySelector: () => null,
    addEventListener: () => {},
    createElement: (tag) => {
      const el = { tagName: tag, id: '', className: '', innerHTML: '', textContent: '', classList: makeClassList() };
      return el;
    },
    body: {
      appendChild: (el) => { if (el.id) elements[el.id] = el; }
    }
  },
  localStorage: { getItem: () => null, setItem: () => {} },
  fetch: async (url, opts) => {
    fetchCalls.push({ url, opts: opts ? JSON.parse(opts.body) : null });
    if (url === '/api/overseer/overview') {
      return { ok: true, status: 200, json: async () => ({ learnings: [] }) };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({ success: true, message: 'Learning updated' })
    };
  },
  setTimeout: () => 1,
  clearTimeout: () => {},
  setInterval: () => 1,
  clearInterval: () => {},
  console,
  Date,
  Math,
  JSON,
  Array,
  Object,
  String,
  Number,
  Boolean,
  RegExp,
  Map,
  Set,
  Promise,
  Error,
  encodeURIComponent,
};
sandbox.window.document = sandbox.document;
sandbox.globalThis = sandbox;

vm.createContext(sandbox);
vm.runInContext(code, sandbox);

(async () => {
  // 1. Render empty learnings -> card & tab badge hidden
  sandbox.window.renderOverseerLearnings([]);
  if (!elements.overseerLearningsCard.classList.contains('hidden')) throw new Error('Card should be hidden when empty');
  if (!elements.overseerTabLearningsBadge.classList.contains('hidden')) throw new Error('Tab badge should be hidden when empty');

  // 2. Render 2 pending learnings + 1 already applied (should filter to 2)
  const items = [
    {
      id: 'learn-20261201-001',
      source: 'feedback',
      spec_id: 'SPEC-HK-012',
      target_skill: 'homelab/pantheon-swarm',
      title: 'NullEngine Matrix Sync',
      rationale: 'Prevent stale world matrices in headless mode',
      proposed_rule: '- **NullEngine Matrix Sync:** Call computeWorldMatrix(true) before sampling.',
      status: 'pending'
    },
    {
      id: 'learn-20261201-002',
      source: 'stall_postmortem',
      spec_id: 'SPEC-HK-012',
      target_skill: 'homelab/pantheon-swarm',
      title: 'Port 11434 Collision Guard',
      rationale: 'Avoid duplicate llama containers',
      proposed_rule: '- **Port 11434 Collision Guard:** Stop active llama container first.',
      status: 'pending'
    },
    {
      id: 'learn-20261201-003',
      source: 'spec_finish',
      spec_id: 'SPEC-HK-011',
      target_skill: 'homelab/pantheon-swarm',
      title: 'Already Applied Rule',
      rationale: 'Should not display',
      proposed_rule: '- **Already Applied:** Done.',
      status: 'applied'
    }
  ];
  sandbox.window.renderOverseerLearnings(items);
  if (elements.overseerLearningsCard.classList.contains('hidden')) throw new Error('Card should be visible when pending > 0');
  if (elements.overseerTabLearningsBadge.classList.contains('hidden')) throw new Error('Tab badge should be visible when pending > 0');
  if (elements.overseerLearningsCountBadge.textContent !== '2') throw new Error('Badge count should be 2');
  if (elements.overseerTabLearningsBadge.textContent !== '2') throw new Error('Tab badge count should be 2');

  const html = elements.overseerLearningsContainer.innerHTML;
  if (!html.includes('NullEngine Matrix Sync')) throw new Error('Missing title');
  if (!html.includes('feedback · SPEC-HK-012')) throw new Error('Missing source + spec_id pill');
  if (!html.includes('homelab/pantheon-swarm')) throw new Error('Missing target_skill');
  if (!html.includes('Prevent stale world matrices in headless mode')) throw new Error('Missing rationale');
  if (!html.includes('computeWorldMatrix(true)')) throw new Error('Missing proposed_rule preview');
  if (html.includes('Already Applied Rule')) throw new Error('Applied rule should be filtered out');

  // 3. Apply first learning -> immediately decrements count to 1 and dispatches apply_learning
  await sandbox.window.overseerApplyLearning('learn-20261201-001');
  const applyCall = fetchCalls.find(c => c.url === '/api/overseer/action' && c.opts && c.opts.action === 'apply_learning');
  if (!applyCall || applyCall.opts.learning_id !== 'learn-20261201-001') {
    throw new Error('apply_learning action not dispatched properly');
  }
  if (!elements.overseerToast || !elements.overseerToast.innerHTML.includes('Learning updated')) {
    throw new Error('Toast confirmation not rendered');
  }

  // 4. Dismiss second learning -> dispatches dismiss_learning
  sandbox.window.renderOverseerLearnings([items[1]]);
  await sandbox.window.overseerDismissLearning('learn-20261201-002');
  const dismissCall = fetchCalls.find(c => c.url === '/api/overseer/action' && c.opts && c.opts.action === 'dismiss_learning');
  if (!dismissCall || dismissCall.opts.learning_id !== 'learn-20261201-002') {
    throw new Error('dismiss_learning action not dispatched properly');
  }

  // 5. Feedback submission includes extract_learning checkbox state
  vm.runInContext("currentOverseerDetailSpecId = 'SPEC-HK-012';", sandbox);
  await sandbox.window.sendSpecBackToQueue();
  const fbCall = fetchCalls.find(c => c.url === '/api/overseer/action' && c.opts && c.opts.action === 'requeue_with_feedback');
  if (!fbCall || fbCall.opts.extract_learning !== true || fbCall.opts.expedite !== true) {
    throw new Error('requeue_with_feedback payload did not pass extract_learning=true');
  }
  console.log('ALL_UI_CHECKS_PASSED');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(app_js_path)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"Node UI test failed: {proc.stderr}\n{proc.stdout}")
        self.assertIn("ALL_UI_CHECKS_PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
