"""FastAPI routes for Omnia Tasks, mounted at ``/api/plugins/omnia-tasks/``."""
from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from .filters import FilterContext, FilterError, evaluate
from .nlp import parse_long
import base64
import urllib.parse
from datetime import datetime, timedelta, timezone

import json
import mimetypes
import re

from . import local as localmode
from .store import (FILE_ID, AuthError, NetworkError, current_mode, get_store, hermes_home, http_get, http_upload,
                    maybe_auto_sync, resolve_token, sync_in_background, todoist_synced)

router = APIRouter()

ALLOWED_COMMANDS = {
    "item_add", "item_update", "item_close", "item_complete", "item_uncomplete", "item_delete",
    "item_move", "item_reorder", "note_add", "note_update", "note_delete",
    "project_add", "project_update", "project_move", "project_delete",
    "section_add", "section_update", "section_delete",
    "label_add", "label_update", "label_delete",
    "reminder_add", "reminder_update", "reminder_delete", "section_reorder",
    "filter_add", "filter_update", "filter_delete",
}
MAX_COMMANDS = 200


async def _json(request: Request, limit: int = 512_000) -> dict[str, Any]:
    body = await request.body()
    if len(body) > limit:
        raise HTTPException(413, "Request too large")
    if not body:
        return {}
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "Expected a JSON object")
    return data


def _token_or_none() -> str | None:
    return resolve_token()


def _same_mode(body: dict[str, Any], store) -> None:
    """Refuse a change made on a page that still shows the other mode's tasks."""
    if body.get("mode") not in (None, store.mode):
        raise HTTPException(409, "Omnia Tasks was switched to another mode in a different window. Nothing was changed; try again.")


@router.get("/status")
def status() -> dict[str, Any]:
    store = get_store()
    state = store.view_state()
    return {"configured": bool(_token_or_none()), "sync": state["sync"]}


@router.get("/state")
def state(sync: str = "auto") -> dict[str, Any]:
    store = get_store()
    token = _token_or_none()
    if sync == "auto":
        maybe_auto_sync(store, token)
    data = store.view_state()
    data["mode"] = store.mode
    data["configured"] = True if store.mode == "local" else bool(token)
    data["has_token"] = bool(token)
    data["today"] = date.today().isoformat()
    return data


@router.post("/sync")
async def sync_now(request: Request) -> dict[str, Any]:
    body = await _json(request)
    store = get_store()
    if store.mode == "local":
        return {"ok": True, "local": True, "summary": {}, "state": _state_payload(store)}
    return await _run_sync(bool(body.get("full")))


def _state_payload(store) -> dict[str, Any]:
    data = store.view_state()
    token = _token_or_none()
    data["mode"] = store.mode
    data["configured"] = True if store.mode == "local" else bool(token)
    data["has_token"] = bool(token)
    data["today"] = date.today().isoformat()
    return data


async def _run_sync(full: bool) -> dict[str, Any]:
    from starlette.concurrency import run_in_threadpool

    token = _token_or_none()
    if not token:
        raise HTTPException(412, "No Todoist API token is saved for this Hermes profile.")
    store = get_store()
    try:
        summary = await run_in_threadpool(store.sync, token, full=full)
    except AuthError as exc:
        raise HTTPException(401, str(exc)) from None
    except NetworkError as exc:
        return {"ok": False, "offline": True, "error": str(exc), "state": store.view_state()}
    return {"ok": True, "summary": summary, "state": store.view_state()}


@router.post("/commands")
async def commands(request: Request) -> dict[str, Any]:
    body = await _json(request)
    cmds = body.get("commands")
    if not isinstance(cmds, list) or not cmds or len(cmds) > MAX_COMMANDS:
        raise HTTPException(422, f"commands must be a list of 1-{MAX_COMMANDS} entries")
    for c in cmds:
        if not isinstance(c, dict) or c.get("type") not in ALLOWED_COMMANDS or not isinstance(c.get("args", {}), dict):
            raise HTTPException(422, f"Unsupported command: {c.get('type') if isinstance(c, dict) else c!r}")
    store = get_store()
    _same_mode(body, store)
    try:
        queued = store.enqueue(cmds)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    token = _token_or_none()
    if token and store.mode != "local":
        sync_in_background(store, token)
    return {"queued": queued, "state": _state_payload(store)}


@router.post("/parse")
async def parse(request: Request) -> dict[str, Any]:
    body = await _json(request)
    text = str(body.get("text") or "")
    st = get_store().view_state()
    start_day = int((st["user"] or {}).get("start_day") or 1)
    original = body.get("original")
    return parse_long(text, st["projects"], st["labels"], st["sections"], start_day=start_day,
                           original=str(original) if original is not None else None)


@router.post("/quick")
async def quick_add(request: Request) -> dict[str, Any]:
    body = await _json(request)
    text = str(body.get("text") or "").strip()
    if not text:
        raise HTTPException(422, "Task name is required")
    store = get_store()
    _same_mode(body, store)
    st = store.view_state()
    user = st["user"] or {}
    parsed = parse_long(text, st["projects"], st["labels"], st["sections"],
                             start_day=int(user.get("start_day") or 1))
    if not parsed["content"]:
        raise HTTPException(422, "Task name is required")
    raw_defaults = body.get("defaults")
    defaults: dict[str, Any] = raw_defaults if isinstance(raw_defaults, dict) else {}
    args: dict[str, Any] = {"content": parsed["content"]}
    project_id = parsed["project_id"] or defaults.get("project_id") or user.get("inbox_project_id")
    if project_id:
        args["project_id"] = project_id
    section_id = parsed["section_id"] or (defaults.get("section_id") if not parsed["project_id"] else None)
    if section_id:
        args["section_id"] = section_id
    if defaults.get("parent_id") and not parsed["project_id"]:
        args["parent_id"] = defaults["parent_id"]
    if body.get("description"):
        args["description"] = str(body["description"])[:16000]
    labels = list(dict.fromkeys([*(defaults.get("labels") or []), *parsed["labels"]]))
    if labels:
        args["labels"] = labels
    priority = parsed["priority"] or defaults.get("priority")
    if priority:
        args["priority"] = int(priority)
    due_string = parsed["due_string"] or defaults.get("due_string")
    if due_string:
        args["due"] = {"string": due_string, "lang": "en"}
    try:
        queued = store.enqueue([{"type": "item_add", "args": args}])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    token = _token_or_none()
    if token and store.mode != "local":
        sync_in_background(store, token)
    return {"temp_id": queued[0]["temp_id"], "args": args, "state": _state_payload(store)}


@router.post("/filter")
async def run_filter(request: Request) -> dict[str, Any]:
    body = await _json(request)
    query = str(body.get("query") or "")[:1000]
    st = get_store().view_state()
    ctx = FilterContext(st["projects"], st["sections"], start_day=int((st["user"] or {}).get("start_day") or 1))
    try:
        return evaluate(query, st["items"], ctx)
    except FilterError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post("/errors/clear")
def clear_errors() -> dict[str, Any]:
    get_store().clear_errors()
    return {"ok": True}


@router.post("/errors/retry")
def retry_errors() -> dict[str, Any]:
    """Send the changes Todoist refused once more."""
    store = get_store()
    n = store.retry_errors()
    token = _token_or_none()
    if n and token and store.mode != "local":
        sync_in_background(store, token)
    return {"queued": n, "state": _state_payload(store)}


@router.get("/completed")
def completed(project_id: str = "", days: int = 14, cursor: str = "") -> dict[str, Any]:
    """Completed-task history (Todoist keeps it server-side; local mode keeps its own log)."""
    store = get_store()
    if store.mode == "local":
        days = max(1, min(int(days), 3650))
        rows = store.completed_local(days, project_id)
        return {"items": rows[:1000], "next_cursor": None, "days": days, "more": len(rows) > 1000}
    token = _token_or_none()
    if not token:
        raise HTTPException(412, "No Todoist API token is saved for this Hermes profile.")
    days = max(1, min(int(days), 90))  # API window limit is 3 months
    until = datetime.now(timezone.utc)
    params = {"since": (until - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "until": until.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": "200"}
    if project_id:
        params["project_id"] = project_id
    if cursor:
        params["cursor"] = cursor
    url = "https://api.todoist.com/api/v1/tasks/completed/by_completion_date?" + urllib.parse.urlencode(params)
    try:
        data = http_get(token, url)
    except AuthError as exc:
        raise HTTPException(401, str(exc)) from None
    except NetworkError as exc:
        raise HTTPException(503, str(exc)) from None
    return {"items": data.get("items") or [], "next_cursor": data.get("next_cursor"), "days": days,
            "more": bool(data.get("next_cursor"))}


MAX_UPLOAD = 25 * 1024 * 1024


@router.post("/upload")
async def upload(request: Request) -> dict[str, Any]:
    """Upload a file to Todoist; returns the file_attachment for a note_add command."""
    body = await _json(request, limit=int(MAX_UPLOAD * 1.4) + 4096)
    name = str(body.get("file_name") or "file")[:200]
    try:
        data = base64.b64decode(str(body.get("data_base64") or ""), validate=True)
    except Exception:
        raise HTTPException(400, "data_base64 is not valid base64") from None
    if not data:
        raise HTTPException(422, "Empty file")
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Todoist attachments are limited to 25 MB here")
    _same_mode(body, get_store())
    if get_store().mode == "local":
        return {"file_attachment": _save_local_file(name, data, str(body.get("file_type") or ""))}
    token = _token_or_none()
    if not token:
        raise HTTPException(412, "No Todoist API token is saved for this Hermes profile.")
    from starlette.concurrency import run_in_threadpool
    try:
        att = await run_in_threadpool(http_upload, token, name, data, str(body.get("file_type") or ""))
    except AuthError as exc:
        raise HTTPException(401, str(exc)) from None
    except NetworkError as exc:
        raise HTTPException(503, str(exc)) from None
    return {"file_attachment": att}


# --------------------------------------------------------------------------- local files

def _files_dir():
    return localmode.data_dir(hermes_home()) / "files"


def _safe_name(name: str) -> str:
    """A file name every platform accepts: no separators, reserved device names or overlong names."""
    stem, dot, ext = re.sub(r"[^\w.\- ()]+", "_", name).strip(" .").rpartition(".")
    stem, ext = (stem, dot + ext[:12]) if dot else (ext, "")
    if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", stem.split(".")[0].strip()):
        stem = "_" + stem
    return ((stem[:50] or "file") + ext).strip(" .") or "file"


def _save_local_file(name: str, data: bytes, file_type: str) -> dict[str, Any]:
    fid = localmode.new_id()
    safe = _safe_name(name)
    localmode.private_dir(_files_dir())
    d = localmode.private_dir(_files_dir() / fid)
    localmode.touch_private(d / safe)
    (d / safe).write_bytes(data)
    ftype = file_type or mimetypes.guess_type(safe)[0] or "application/octet-stream"
    return {"file_name": safe, "file_type": ftype, "file_size": len(data), "upload_state": "completed",
            "resource_type": "image" if ftype.startswith("image/") else "file", "local_file_id": fid,
            "file_url": f"local:{fid}"}


@router.get("/files/{fid}")
def get_local_file(fid: str) -> dict[str, Any]:
    """Local attachments as base64 (the renderer turns them into blob URLs)."""
    if not FILE_ID.fullmatch(fid):
        raise HTTPException(404, "Not found")
    d = _files_dir() / fid
    files = [f for f in d.iterdir() if f.is_file()] if d.is_dir() else []
    if not files:
        raise HTTPException(404, "Not found")
    f = files[0]
    return {"file_name": f.name, "file_type": mimetypes.guess_type(f.name)[0] or "application/octet-stream",
            "data_base64": base64.b64encode(f.read_bytes()).decode()}


# --------------------------------------------------------------------------- settings / mode

def _settings_payload() -> dict[str, Any]:
    home = hermes_home()
    mode = current_mode()
    local_store = get_store("local")
    lv = local_store.view_state()
    out: dict[str, Any] = {
        "mode": mode, "chosen": localmode.read_settings(home).get("mode"), "has_token": bool(_token_or_none()),
        "todoist_synced": todoist_synced(),
        "local_counts": {"projects": len(lv["projects"]), "tasks": len([i for i in lv["items"] if not i.get("checked")])},
    }
    if out["todoist_synced"]:
        tv = get_store("todoist").view_state()
        out["todoist_counts"] = {"projects": len(tv["projects"]), "tasks": len([i for i in tv["items"] if not i.get("checked")])}
    return out


@router.get("/settings")
def settings_get() -> dict[str, Any]:
    return _settings_payload()


@router.post("/settings")
async def settings_set(request: Request) -> dict[str, Any]:
    body = await _json(request)
    mode = body.get("mode")
    if mode not in localmode.MODES:
        raise HTTPException(422, "mode must be 'local' or 'todoist'")
    if mode == "todoist" and not _token_or_none():
        raise HTTPException(412, "Add your Todoist API token in Hermes under Settings → Plugins → Omnia Tasks before switching to Todoist sync.")
    home = hermes_home()
    settings = localmode.read_settings(home)
    settings["mode"] = mode
    localmode.write_settings(home, settings)
    store = get_store(mode)
    if mode == "todoist":
        token = _token_or_none()
        if token:
            sync_in_background(store, token)
    return {**_settings_payload(), "state": _state_payload(store)}


@router.post("/import-from-todoist")
async def import_from_todoist(request: Request) -> dict[str, Any]:
    """Copy the Todoist cache into the local database (replaces local data). One-way, one-time."""
    body = await _json(request)
    if body.get("confirm") is not True:
        raise HTTPException(422, "Send {\"confirm\": true}: this replaces everything in Local mode.")
    if not todoist_synced():
        raise HTTPException(412, "There is no synced Todoist data to copy yet.")
    src = get_store("todoist").view_state()
    counts = get_store("local").replace_all(src, src.get("user") or {})
    return {"copied": counts, **_settings_payload()}
