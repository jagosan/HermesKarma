"""Overseer API routes for SPEC-HK-010 (TASK-HK-143).

REST & SSE endpoints for overseer state monitoring.
"""
import asyncio
import json
import os
from pathlib import Path

from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from api.services.overseer_service import overseer_service

router = APIRouter(prefix="/api/overseer", tags=["Overseer"])

# SSE headers: disable caches/proxies so deltas reach the frontend at intended cadence.
SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform, must-revalidate",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

# Constants
HERMES_DIR = Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()
KANBAN_SPEC_QUEUE_PATH = HERMES_DIR.parent / "obsidian/vault/boards/Kanban-Spec-Queue.md"
CR_RUNNER_STATE_PATH = Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser() / "cr_runner_state.json"


@router.get("/overview")
async def get_overview():
    """Get complete unified state of all projects, spec queue, runner status."""
    return overseer_service.get_overview()


@router.get("/state")
async def get_state():
    """Alias for /overview returning unified Overseer state including pending learnings (SPEC-HK-012)."""
    return overseer_service.get_state()


@router.get("/spec/{spec_id}")
async def get_spec_details(spec_id: str):
    """Get detailed information for a specific spec."""
    return overseer_service.get_spec_details(spec_id)


@router.get("/logs")
async def get_logs(lines: int = Query(100, ge=1, le=1000)):
    """Get recent execution logs from cr_runner.log and cr_governor.log."""
    return overseer_service.get_logs(lines)


@router.get("/image")
async def get_overseer_image(path: str = Query(...)):
    """Safely stream image artifacts from homelab repositories or vault."""
    clean_path = Path(path).resolve()
    allowed_roots = [
        Path("/home/jagosan/repos").resolve(),
        Path("/home/jagosan/obsidian/vault").resolve(),
        Path("/home/jagosan/.hermes").resolve(),
    ]
    if not any(str(clean_path).startswith(str(root)) for root in allowed_roots):
        raise HTTPException(status_code=403, detail="Path outside allowed homelab workspace roots")

    if not clean_path.exists() or not clean_path.is_file():
        raise HTTPException(status_code=404, detail="Image file not found")

    suffix = clean_path.suffix.lower()
    media_map = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".svg": "image/svg+xml",
        ".gif": "image/gif",
    }
    return FileResponse(clean_path, media_type=media_map.get(suffix, "application/octet-stream"))


@router.get("/stream")
async def stream_overseer_updates(
    interval: float = Query(2.0, ge=0.01, le=10.0),
    max_events: int = Query(None, ge=1, description="Maximum events to emit before closing stream"),
):
    """Server-Sent Events stream for overseer state updates.

    Emits deltas when cr_runner_state.json mtime, lockfile state, or queue
    board mtime changes. Supports ?max_events=N to prevent test client hangs.
    """
    last_mtime = None
    last_lockfile = None
    event_count = 0

    async def generate_events():
        nonlocal last_mtime, last_lockfile, event_count

        while True:
            try:
                # Check cr_runner_state.json mtime
                if CR_RUNNER_STATE_PATH.exists():
                    current_mtime = CR_RUNNER_STATE_PATH.stat().st_mtime
                else:
                    current_mtime = None

                # Check lockfile state
                runner_paused_path = HERMES_DIR / "runner_paused"
                current_lockfile = runner_paused_path.exists()

                # Check Kanban-Spec-Queue.md mtime
                if KANBAN_SPEC_QUEUE_PATH.exists():
                    queue_mtime = KANBAN_SPEC_QUEUE_PATH.stat().st_mtime
                else:
                    queue_mtime = None

                # Emit if state changed or if bounded by max_events
                if (
                    max_events is not None
                    or current_mtime != last_mtime
                    or current_lockfile != last_lockfile
                    or queue_mtime != last_mtime
                ):
                    overview = overseer_service.get_overview()
                    data = {
                        "timestamp": overview["timestamp"],
                        "kanban_spec_queue": overview["kanban_spec_queue"]["counts"],
                        "runner_state": overview["runner_state"],
                        "lockfile_paused": current_lockfile,
                    }

                    yield f"data: {json.dumps(data)}\n\n"
                    event_count += 1

                    # Update last known state
                    last_mtime = current_mtime if current_mtime is not None else queue_mtime
                    last_lockfile = current_lockfile

                # Check max_events limit
                if max_events is not None and event_count >= max_events:
                    break

                await asyncio.sleep(interval)

            except asyncio.CancelledError:
                break
            except Exception:
                # On error, emit an error event and stop
                yield "data: {\"error\": \"stream error\"}\n\n"
                break

    return StreamingResponse(
        generate_events(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


class OverseerActionRequest(BaseModel):
    """Operator action request payload (SPEC-HK-011 / SPEC-HK-012)."""
    action: Optional[str] = None
    spec_id: Optional[str] = None
    notes: Optional[str] = ""
    target_column: Optional[str] = None
    feedback: Optional[str] = None
    expedite: Optional[bool] = False
    extract_learning: Optional[bool] = True
    learning_id: Optional[str] = None
    id: Optional[str] = None


@router.post("/action")
async def execute_action(action_request: OverseerActionRequest):
    """Execute operator commands with validation and atomic file mutations."""
    action = action_request.action
    spec_id = action_request.spec_id

    valid_actions = [
        "pause_runner",
        "resume_runner",
        "expedite_spec",
        "archive_spec",
        "step_phase",
        "move_spec",
        "requeue_with_feedback",
        "apply_learning",
        "dismiss_learning",
    ]

    if not action:
        raise HTTPException(status_code=400, detail="Action is required")

    if action not in valid_actions:
        raise HTTPException(status_code=400, detail=f"Invalid action. Must be one of: {valid_actions}")

    # Validate spec_id for actions that require it
    if action in ["expedite_spec", "archive_spec", "move_spec", "requeue_with_feedback"]:
        if not spec_id:
            raise HTTPException(status_code=400, detail="spec_id is required for this action")

    learning_id = action_request.learning_id or action_request.id or action_request.spec_id
    if action in ["apply_learning", "dismiss_learning"]:
        if not learning_id:
            raise HTTPException(status_code=400, detail="learning_id is required for this action")

    try:
        if action == "pause_runner":
            result = overseer_service.pause_runner()
        elif action == "resume_runner":
            result = overseer_service.resume_runner()
        elif action == "expedite_spec":
            result = overseer_service.expedite_spec(spec_id)
        elif action == "archive_spec":
            result = overseer_service.archive_spec(spec_id)
        elif action == "step_phase":
            result = overseer_service.step_phase()
        elif action == "move_spec":
            if not action_request.target_column:
                raise HTTPException(status_code=400, detail="target_column is required for move_spec")
            result = overseer_service.move_spec(spec_id, action_request.target_column)
        elif action == "requeue_with_feedback":
            extract_learning = True if action_request.extract_learning is None else bool(action_request.extract_learning)
            result = overseer_service.requeue_with_feedback(
                spec_id,
                feedback=action_request.feedback or "",
                expedite=bool(action_request.expedite),
                extract_learning=extract_learning,
            )
        elif action == "apply_learning":
            result = overseer_service.apply_learning(learning_id)
        elif action == "dismiss_learning":
            result = overseer_service.dismiss_learning(learning_id)

        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to execute {action}: {str(e)}")
