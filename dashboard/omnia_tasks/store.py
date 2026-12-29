"""SQLite store: local tasks, plus an offline command queue and Todoist Sync API v1 engine.

Model: the ``resources`` table holds the last server-confirmed state. Pending writes
live in ``queue``. Reads return *base state + replay(queue)*, so optimistic edits show
instantly, survive full re-syncs, and vanish cleanly if the server rejects them.
"""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from .nlp import resolve_date
from . import local as localmode

SYNC_URL = "https://api.todoist.com/api/v1/sync"
RESOURCE_TYPES = ["projects", "items", "labels", "filters", "notes", "sections", "reminders",
                  "collaborators", "collaborator_states", "user"]
RESOURCE_TABLES = ["projects", "items", "labels", "filters", "notes", "sections", "reminders",
                   "collaborators", "collaborator_states"]
USER_KEYS = {"id", "full_name", "email", "inbox_project_id", "tz_info", "start_day", "next_week",
             "date_format", "time_format", "lang", "daily_goal", "karma", "is_premium", "start_page"}
BATCH = 100
_TEMPORARY = (429, 500, 502, 503, 504)  # keep the change queued and try again later
AUTO_SYNC_SECONDS = 20


class AuthError(RuntimeError):
    pass


class NetworkError(RuntimeError):
    pass


class RequestRefused(NetworkError):
    """Todoist answered, but would not accept the request as sent (HTTP 400, 413 or 422)."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The API does not redirect. Following one could carry the token to another host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# --------------------------------------------------------------------------- token

def hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def resolve_token() -> Optional[str]:
    """The Todoist token for the active Hermes profile, through Hermes's own secret lookup.

    Never reads ``.env`` files and never falls back to another profile's key. Never logged."""
    try:
        from agent.secret_scope import get_secret  # type: ignore
    except ImportError:  # outside Hermes (unit tests)
        get_secret = os.environ.get
    for key in ("TODOIST_API_KEY", "TODOIST_API_TOKEN"):
        try:
            val = get_secret(key)
        except Exception:  # no profile scope is active: treat as not configured
            return None
        if val and val.strip():
            return val.strip()
    return None


# --------------------------------------------------------------------------- transport

def http_sync(token: str, form: dict[str, str], timeout: float = 25.0) -> dict[str, Any]:
    data = urllib.parse.urlencode(form).encode()
    req = urllib.request.Request(SYNC_URL, data=data, method="POST", headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Request-Id": str(uuid.uuid4()),
    })
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        if exc.code in (401, 403):
            raise AuthError(f"Todoist rejected the API token (HTTP {exc.code}).") from None
        kind = RequestRefused if exc.code in (400, 413, 422) else NetworkError
        raise kind(f"Todoist HTTP {exc.code}: {body}") from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        raise NetworkError(f"Todoist unreachable: {exc}") from None


def http_get(token: str, url: str, timeout: float = 25.0) -> Any:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise AuthError(f"Todoist rejected the API token (HTTP {exc.code}).") from None
        raise NetworkError(f"Todoist HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}") from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        raise NetworkError(f"Todoist unreachable: {exc}") from None


def http_upload(token: str, file_name: str, data: bytes, content_type: str, timeout: float = 60.0) -> dict[str, Any]:
    """POST /api/v1/uploads (multipart) and return the file_attachment object."""
    boundary = uuid.uuid4().hex
    safe = file_name.replace('"', "").replace("\r", "").replace("\n", "") or "file"
    body = b"".join([
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file_name\"\r\n\r\n{safe}\r\n".encode(),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{safe}\"\r\n"
        f"Content-Type: {content_type or 'application/octet-stream'}\r\n\r\n".encode(),
        data, f"\r\n--{boundary}--\r\n".encode(),
    ])
    req = urllib.request.Request("https://api.todoist.com/api/v1/uploads", data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": f"multipart/form-data; boundary={boundary}",
        "X-Request-Id": str(uuid.uuid4())})
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise NetworkError(f"Upload failed (HTTP {exc.code}): {exc.read().decode('utf-8', 'replace')[:300]}") from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        raise NetworkError(f"Todoist unreachable: {exc}") from None


# --------------------------------------------------------------------------- replay

def _descendants(items: dict[str, dict], root: str) -> list[str]:
    kids: dict[str, list[str]] = {}
    for it in items.values():
        if it.get("parent_id"):
            kids.setdefault(it["parent_id"], []).append(it["id"])
    out, stack, seen = [], [root], {root}
    while stack:
        for k in kids.get(stack.pop(), []):
            if k not in seen:
                seen.add(k)
                out.append(k)
                stack.append(k)
    return out


def _local_due(due_arg: Any, start_day: int) -> Optional[dict[str, Any]]:
    if due_arg is None:
        return None
    if not isinstance(due_arg, dict):
        return None
    string = due_arg.get("string")
    if due_arg.get("date"):
        return {"date": due_arg["date"], "string": string or due_arg["date"],
                "is_recurring": bool(due_arg.get("is_recurring")), "lang": "en", "timezone": None}
    if not string:
        return None
    r = resolve_date(string, date.today(), start_day)
    if r is None:
        return {"date": None, "string": string, "is_recurring": string.lower().startswith("every"),
                "lang": "en", "timezone": None, "_unresolved": True}
    if r.get("date") is None:
        return None
    return {"date": r.get("datetime") or r["date"], "string": string, "is_recurring": r["is_recurring"],
            "lang": "en", "timezone": None, "_estimate": True}


def apply_command(state: dict[str, dict[str, dict]], cmd: dict[str, Any], start_day: int = 1,
                  inbox_id: Optional[str] = None) -> None:
    """Mirror the server's effect of one Sync command on an in-memory state."""
    t, a = cmd["type"], cmd.get("args") or {}
    items, notes = state["items"], state["notes"]
    if t == "item_add":
        tid = cmd.get("temp_id") or str(uuid.uuid4())
        siblings = [i for i in items.values() if i.get("project_id") == a.get("project_id", inbox_id)
                    and i.get("parent_id") == a.get("parent_id") and i.get("section_id") == a.get("section_id")]
        parent = items.get(a.get("parent_id"))  # a sub-task lives where its parent lives
        items[tid] = {
            "id": tid, "content": a.get("content", ""), "description": a.get("description", ""),
            "project_id": parent["project_id"] if parent else a.get("project_id") or inbox_id,
            "section_id": parent.get("section_id") if parent else a.get("section_id"), "parent_id": a.get("parent_id"),
            "priority": int(a.get("priority") or 1), "labels": list(a.get("labels") or []),
            "due": _local_due(a.get("due"), start_day), "checked": False, "is_deleted": False,
            "child_order": a.get("child_order", max([int(i.get("child_order") or 0) for i in siblings] + [0]) + 1),
            "day_order": -1, "added_at": _now_iso(), "note_count": 0, "is_collapsed": False,
            "deadline": a.get("deadline"), "duration": a.get("duration"), "_pending": True,
        }
    elif t == "item_update" and a.get("id") in items:
        it = items[a["id"]]
        for key in ("content", "description", "priority", "labels", "deadline", "duration", "is_collapsed",
                    "responsible_uid"):
            if key in a:
                it[key] = a[key]
        if "due" in a:
            it["due"] = _local_due(a["due"], start_day)
        it["_pending"] = True
    elif t in ("item_close", "item_complete") and a.get("id") in items:
        for iid in [a["id"], *_descendants(items, a["id"])]:
            items[iid]["checked"] = True
            items[iid]["completed_at"] = _now_iso()
            items[iid]["_pending"] = True
    elif t == "item_uncomplete" and a.get("id") in items:
        iid, seen = a["id"], set()
        while iid in items and iid not in seen:  # parents reopen too, or the task would be hidden
            seen.add(iid)
            items[iid].update(checked=False, completed_at=None, _pending=True)
            iid = items[iid].get("parent_id")
    elif t == "item_delete" and a.get("id") in items:
        for iid in [a["id"], *_descendants(items, a["id"])]:
            items.pop(iid, None)
    elif t == "item_move" and a.get("id") in items:
        it = items[a["id"]]
        if "project_id" in a:
            it.update(project_id=a["project_id"], section_id=None, parent_id=None)
        elif "section_id" in a:
            sec = state["sections"].get(a["section_id"])
            it.update(section_id=a["section_id"], parent_id=None, project_id=sec["project_id"] if sec else it["project_id"])
        elif "parent_id" in a:
            par = items.get(a["parent_id"])
            it.update(parent_id=a["parent_id"], project_id=par["project_id"] if par else it["project_id"],
                      section_id=par.get("section_id") if par else None)
        for d in _descendants(items, it["id"]):
            items[d]["project_id"] = it["project_id"]
            items[d]["section_id"] = it["section_id"]
        it["_pending"] = True
    elif t == "item_reorder":
        for row in a.get("items") or []:
            if row.get("id") in items:
                items[row["id"]]["child_order"] = row.get("child_order")
    elif t == "note_add":
        nid = cmd.get("temp_id") or str(uuid.uuid4())
        notes[nid] = {"id": nid, "item_id": a.get("item_id"), "content": a.get("content", ""),
                      "posted_at": _now_iso(), "is_deleted": False, "_pending": True,
                      **({"file_attachment": a["file_attachment"]} if a.get("file_attachment") else {})}
        if a.get("item_id") in items:
            items[a["item_id"]]["note_count"] = int(items[a["item_id"]].get("note_count") or 0) + 1
    elif t == "note_update" and a.get("id") in notes:
        notes[a["id"]]["content"] = a.get("content", notes[a["id"]]["content"])
    elif t == "note_delete" and a.get("id") in notes:
        n = notes.pop(a["id"])
        if n.get("item_id") in items:
            items[n["item_id"]]["note_count"] = max(0, int(items[n["item_id"]].get("note_count") or 1) - 1)
    elif t in ("project_add", "section_add", "label_add", "filter_add"):
        table = t.split("_")[0] + "s"
        rid = cmd.get("temp_id") or str(uuid.uuid4())
        row = {"id": rid, "is_deleted": False, "_pending": True, **a}
        if table == "projects":
            row.setdefault("color", "charcoal")
            row.setdefault("child_order", len(state["projects"]) + 1)
            row.setdefault("view_style", "list")
        if table == "sections":
            row.setdefault("section_order", len([s for s in state["sections"].values()
                                                 if s.get("project_id") == a.get("project_id")]) + 1)
        if table in ("labels", "filters"):
            row.setdefault("color", "charcoal")
            row.setdefault("item_order", len(state[table]) + 1)
        state[table][rid] = row
    elif t in ("project_update", "section_update", "label_update", "filter_update"):
        table = t.split("_")[0] + "s"
        row = state[table].get(str(a.get("id") or ""))
        if row:
            if table == "labels" and "name" in a and a["name"] != row.get("name"):
                old = row.get("name")
                for it in items.values():
                    it["labels"] = [a["name"] if l == old else l for l in it.get("labels") or []]
            row.update({k: v for k, v in a.items() if k != "id"})
    elif t == "reminder_add":
        rid = cmd.get("temp_id") or str(uuid.uuid4())
        row = {"id": rid, "item_id": a.get("item_id"), "type": a.get("type", "absolute"),
               "minute_offset": a.get("minute_offset"), "is_deleted": False, "_pending": True}
        if a.get("due"):
            row["due"] = _local_due(a["due"], start_day)
        state["reminders"][rid] = row
    elif t == "reminder_update" and str(a.get("id") or "") in state["reminders"]:
        row = state["reminders"][str(a["id"])]
        if "minute_offset" in a:
            row["minute_offset"] = a["minute_offset"]
        if "due" in a:
            row["due"] = _local_due(a["due"], start_day)
    elif t == "reminder_delete":
        state["reminders"].pop(str(a.get("id") or ""), None)
    elif t == "section_reorder":
        for row in a.get("sections") or []:
            if row.get("id") in state["sections"]:
                state["sections"][row["id"]]["section_order"] = row.get("section_order")
    elif t == "project_move" and str(a.get("id") or "") in state["projects"]:
        state["projects"][str(a["id"])]["parent_id"] = a.get("parent_id")
    elif t in ("project_delete", "section_delete", "label_delete", "filter_delete"):
        table = t.split("_")[0] + "s"
        row = state[table].pop(str(a.get("id") or ""), None)
        if row and table == "projects":
            doomed = {row["id"]}
            changed = True
            while changed:
                changed = False
                for p in list(state["projects"].values()):
                    if p.get("parent_id") in doomed and p["id"] not in doomed:
                        doomed.add(p["id"])
                        state["projects"].pop(p["id"], None)
                        changed = True
            for iid in [i for i, it in items.items() if it.get("project_id") in doomed]:
                items.pop(iid, None)
        elif row and table == "sections":
            for iid in [i for i, it in items.items() if it.get("section_id") == row["id"]]:
                for x in [iid, *_descendants(items, iid)]:
                    items.pop(x, None)
        elif row and table == "labels":
            for it in items.values():
                it["labels"] = [l for l in it.get("labels") or [] if l != row.get("name")]


def _ids_in(value: Any, key: str = "") -> set[str]:
    if isinstance(value, str):
        return {value} if key == "id" or key.endswith("_id") else set()
    if isinstance(value, dict):
        return set().union(*(_ids_in(v, k) for k, v in value.items()))
    if isinstance(value, list):
        return set().union(*(_ids_in(v, key) for v in value))
    return set()


def _sendable(queue: list[dict[str, Any]], waiting: set[str]) -> list[dict[str, Any]]:
    """Queued changes that do not have to wait for one Todoist could not take yet.

    While anything waits, only additions and edits of unrelated things may pass it. A delete, move,
    completion or reorder could otherwise reach a task before the change that takes it out of the way."""
    held: set[str] = set()
    out = []
    for cmd in queue:
        args = cmd["args"]
        if (cmd["uuid"] in waiting or _ids_in(args) & held
                or (waiting and not cmd["type"].endswith(("_add", "_update")))):
            held |= {x for x in (cmd["temp_id"], args.get("id")) if x}
        else:
            out.append(cmd)
    return out


def _remap_ids(value: Any, mapping: dict[str, str], key: str = "") -> Any:
    """Swap temporary ids for real ones in id fields only, never in text the user typed."""
    if isinstance(value, str):
        return mapping.get(value, value) if key == "id" or key.endswith("_id") else value
    if isinstance(value, list):
        return [_remap_ids(v, mapping, key) for v in value]
    if isinstance(value, dict):
        return {k: _remap_ids(v, mapping, k) for k, v in value.items()}
    return value


# --------------------------------------------------------------------------- local-mode rules

FILE_ID = re.compile(r"[0-9a-f]{16,32}")


def _local_files(state: dict[str, dict[str, dict]]) -> set[str]:
    ids = {str((n.get("file_attachment") or {}).get("local_file_id") or "") for n in state["notes"].values()}
    return {i for i in ids if FILE_ID.fullmatch(i)}


def _drop_orphans(state: dict[str, dict[str, dict]]) -> None:
    """Comments, reminders and sections go with the task or project they belong to."""
    for table, ref, owner in (("sections", "project_id", "projects"), ("notes", "item_id", "items"),
                              ("reminders", "item_id", "items")):
        for rid in [r for r, row in state[table].items() if row.get(ref) not in state[owner]]:
            del state[table][rid]


def _is_inside(rows: dict[str, dict], rid: Any, root: Any) -> bool:
    seen = set()
    while rid in rows and rid not in seen:
        if rid == root:
            return True
        seen.add(rid)
        rid = rows[rid].get("parent_id")
    return False


_TABLE_OF = {"item": "items", "note": "notes", "project": "projects", "section": "sections", "label": "labels",
             "reminder": "reminders", "filter": "filters"}
_NOUN = {"items": "Task", "notes": "Comment", "projects": "Project", "sections": "Section", "labels": "Label",
         "reminders": "Reminder", "filters": "Filter"}


def _check_local(state: dict[str, dict[str, dict]], t: str, a: dict[str, Any], inbox: Optional[str],
                 start_day: int, new_id: Optional[str] = None) -> None:
    """Refuse what the Todoist server would refuse, so a bad change never hides or strands a task."""
    kind, _, verb = t.partition("_")

    def need(table: str, rid: Any) -> None:
        if rid not in state[table]:
            raise ValueError(f"{_NOUN[table]} not found.")

    if verb == "add" and new_id in state[_TABLE_OF[kind]]:
        raise ValueError("That id is already in use.")
    if verb == "update" and any(k in a for k in ("project_id", "parent_id", "item_id", "section_id")):
        raise ValueError("Use a move to put this somewhere else.")
    if verb == "reorder":
        rows = a["items" if kind == "item" else "sections"]
        if not all(isinstance(r.get("child_order" if kind == "item" else "section_order"), int) for r in rows):
            raise ValueError("Order must be a number.")
    if not isinstance(a.get("child_order") or 0, int):
        raise ValueError("Order must be a number.")
    if kind in ("project", "section", "label", "filter") and (verb == "add" or "name" in a) and verb in ("add", "update"):
        name = a.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{_NOUN[_TABLE_OF[kind]]} name is required")
        if kind == "label" and any(l.get("name", "").lower() == name.strip().lower() and rid != a.get("id")
                                   for rid, l in state["labels"].items()):
            raise ValueError(f"There is already a label called {name.strip()!r}.")
    if verb not in ("add", "reorder"):
        need(_TABLE_OF[kind], a.get("id"))
    for key, table in (("project_id", "projects"), ("section_id", "sections"), ("item_id", "items"),
                       ("parent_id", "projects" if kind == "project" else "items")):
        if a.get(key) is not None:
            need(table, a[key])
    if t in ("note_add", "reminder_add"):
        need("items", a.get("item_id"))
    if t == "section_add":
        need("projects", a.get("project_id"))
    if t in ("item_move", "project_move") and a.get("parent_id") \
            and _is_inside(state[_TABLE_OF[kind]], a["parent_id"], a["id"]):
        raise ValueError(f"A {kind if kind == 'project' else 'task'} can't be moved inside itself.")
    if t == "item_move" and not any(a.get(k) for k in ("project_id", "section_id", "parent_id")):
        raise ValueError("Choose where to move the task.")
    if inbox and t in ("project_delete", "project_move") and _is_inside(state["projects"], inbox, a["id"]):
        raise ValueError("The Inbox can't be moved or deleted.")
    if kind == "item" and verb in ("add", "update"):
        if (verb == "add" or "content" in a) and not str(a.get("content") or "").strip():
            raise ValueError("Task name is required")
        if a.get("priority") is not None and a["priority"] not in (1, 2, 3, 4):
            raise ValueError("Priority must be 1 to 4.")
        if not all(isinstance(x, str) for x in a.get("labels") or []):
            raise ValueError("Labels must be text.")
    if kind in ("item", "reminder") and a.get("due") is not None:
        old = ((state["items"].get(a.get("id")) or {}).get("due") or {}) if t == "item_update" else {}
        err = localmode.check_due_arg(a["due"], start_day, known_rule=old.get("string"))
        if err:
            raise ValueError(err)
    if t == "reminder_add" and a.get("type", "absolute") == "absolute":
        due = a.get("due") or {}
        if not (due.get("date") or due.get("string")):
            raise ValueError("Choose when to be reminded.")
        if due.get("is_recurring") or localmode.is_recurring_phrase(str(due.get("string") or "")):
            raise ValueError("Reminders can't repeat in Local mode.")


# --------------------------------------------------------------------------- store

class Store:
    """One SQLite file. Several Hermes processes may open it, so every change is a single
    ``BEGIN IMMEDIATE`` transaction that reads and writes on the same connection."""

    def __init__(self, db_path: Path, mode: str = "todoist"):
        self.db_path = db_path
        self.mode = mode
        localmode.private_dir(db_path.parent)
        localmode.touch_private(db_path)
        self.lock = threading.RLock()
        self.sync_lock = threading.Lock()
        self._init()
        self.status: dict[str, Any] = {"online": None, "error": None, "syncing": False}
        self.failures, self.retry_at = 0, 0.0  # automatic sync waits longer after each failure
        if mode == "local":
            self._bootstrap_local()
            self._sweep_files()

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=30, check_same_thread=False, isolation_level=None)

    @contextlib.contextmanager
    def _conn(self, conn: Optional[sqlite3.Connection] = None, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        """A transaction, or the caller's own one when ``conn`` is given."""
        if conn is not None:
            yield conn
            return
        c = self._open()
        try:
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")
        finally:
            c.close()

    def _init(self) -> None:
        with contextlib.closing(self._open()) as c:
            for attempt in range(50):  # switching to WAL needs a moment alone with the file
                try:
                    c.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError:
                    if attempt == 49:
                        raise
                    time.sleep(0.05)
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS resources (type TEXT, id TEXT, data TEXT, PRIMARY KEY(type, id))")
            c.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS queue (seq INTEGER PRIMARY KEY AUTOINCREMENT, uuid TEXT UNIQUE,"
                      " type TEXT, temp_id TEXT, args TEXT, created_at TEXT, attempts INTEGER DEFAULT 0)")
            c.execute("CREATE TABLE IF NOT EXISTS errors (seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT,"
                      " command TEXT, message TEXT, temp_id TEXT, args TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS completed (seq INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT,"
                      " project_id TEXT, completed_at TEXT, data TEXT)")

    # meta ------------------------------------------------------------------
    def meta(self, key: str, default: Any = None, conn: Optional[sqlite3.Connection] = None) -> Any:
        with self._conn(conn, write=False) as c:
            row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key: str, value: Any, conn: Optional[sqlite3.Connection] = None) -> None:
        with self._conn(conn) as c:
            c.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, json.dumps(value)))

    # base state --------------------------------------------------------------
    def base_state(self, conn: Optional[sqlite3.Connection] = None) -> dict[str, dict[str, dict]]:
        state: dict[str, dict[str, dict]] = {t: {} for t in RESOURCE_TABLES}
        with self._conn(conn, write=False) as c:
            for typ, rid, data in c.execute("SELECT type, id, data FROM resources"):
                if typ in state:
                    state[typ][rid] = json.loads(data)
        return state

    def pending(self, conn: Optional[sqlite3.Connection] = None) -> list[dict[str, Any]]:
        with self._conn(conn, write=False) as c:
            rows = c.execute("SELECT seq, uuid, type, temp_id, args, attempts FROM queue ORDER BY seq").fetchall()
        return [{"seq": r[0], "uuid": r[1], "type": r[2], "temp_id": r[3], "args": json.loads(r[4]),
                 "attempts": r[5]} for r in rows]

    def view_state(self) -> dict[str, Any]:
        with self.lock, self._conn(write=False) as c:  # one snapshot
            state = self.base_state(c)
            user = self.meta("user", {}, c) or {}
            start_day = int(user.get("start_day") or 1)
            inbox = user.get("inbox_project_id")
            queue = self.pending(c)
            for cmd in queue:
                apply_command(state, cmd, start_day, inbox)
            errors = self.recent_errors(conn=c)
            last_sync, sync_token = self.meta("last_sync", None, c), self.meta("sync_token", None, c)
            mapping = self.meta("temp_id_mapping", {}, c)
        return {
            "projects": list(state["projects"].values()),
            "sections": list(state["sections"].values()),
            "labels": list(state["labels"].values()),
            "filters": list(state["filters"].values()),
            "items": [i for i in state["items"].values() if not i.get("is_deleted")],
            "notes": [n for n in state["notes"].values() if not n.get("is_deleted")],
            "reminders": [r for r in state["reminders"].values() if not r.get("is_deleted")],
            "collaborators": list(state["collaborators"].values()),
            "collaborator_states": list(state["collaborator_states"].values()),
            "user": user,
            "sync": {
                **self.status,
                "mode": self.mode,
                "pending": len(queue),
                "last_sync": last_sync,
                "has_synced": self.mode == "local" or bool(sync_token),
                "errors": errors,
                "temp_id_mapping": mapping,
            },
        }

    def recent_errors(self, limit: int = 50, conn: Optional[sqlite3.Connection] = None) -> list[dict[str, Any]]:
        """Changes Todoist refused, newest first, with the text the user typed."""
        with self._conn(conn, write=False) as c:
            rows = c.execute("SELECT seq, at, command, message, args FROM errors ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for seq, at, command, message, raw in rows:
            args = json.loads(raw or "{}")
            text = "\n".join(str(args[k]) for k in ("content", "name", "query", "description") if args.get(k))
            out.append({"seq": seq, "at": at, "command": command, "message": message, "text": text})
        return out

    def clear_errors(self) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM errors")

    def retry_errors(self) -> int:
        """Queue every refused change again, in its original order and with its original temporary id."""
        with self.lock, self._conn() as c:
            known = self.meta("temp_id_mapping", {}, c) or {}
            rows = c.execute("SELECT command, temp_id, args FROM errors ORDER BY seq").fetchall()
            for command, temp_id, args in rows:
                c.execute("INSERT INTO queue(uuid, type, temp_id, args, created_at) VALUES(?,?,?,?,?)",
                          (str(uuid.uuid4()), command, temp_id,
                           json.dumps(_remap_ids(json.loads(args or "{}"), known)), _now_iso()))
            c.execute("DELETE FROM errors")
        return len(rows)

    def _refuse(self, c: sqlite3.Connection, cmd: dict[str, Any], message: str) -> None:
        if not c.execute("DELETE FROM queue WHERE uuid=?", (cmd["uuid"],)).rowcount:
            return  # another process already recorded it
        c.execute("INSERT INTO errors(at, command, message, temp_id, args) VALUES(?,?,?,?,?)",
                  (_now_iso(), cmd["type"], message[:500], cmd["temp_id"], json.dumps(cmd["args"])))

    # writes ----------------------------------------------------------------
    def enqueue(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self.mode == "local":
            return self.apply_local(commands)
        out = []
        with self.lock, self._conn() as c:
            # An edit made just before the page learned a new task's real id still names the temporary one.
            known = self.meta("temp_id_mapping", {}, c) or {}
            for cmd in commands:
                typ = str(cmd.get("type") or "")
                if not typ or not typ.replace("_", "").isalpha():
                    raise ValueError(f"invalid command type {typ!r}")
                cuuid = str(uuid.uuid4())
                temp_id = cmd.get("temp_id")
                if typ.endswith("_add") and not temp_id:
                    temp_id = str(uuid.uuid4())
                c.execute("INSERT INTO queue(uuid, type, temp_id, args, created_at) VALUES(?,?,?,?,?)",
                          (cuuid, typ, temp_id, json.dumps(_remap_ids(cmd.get("args") or {}, known)), _now_iso()))
                out.append({"uuid": cuuid, "type": typ, "temp_id": temp_id})
        return out

    # local mode ------------------------------------------------------------
    def _bootstrap_local(self) -> None:
        with self.lock, self._conn() as c:
            if self.meta("user", None, c):
                return
            inbox = {"id": localmode.LOCAL_INBOX_ID, "name": "Inbox", "inbox_project": True, "color": "charcoal",
                     "child_order": 0, "view_style": "list", "parent_id": None, "is_deleted": False,
                     "is_archived": False, "is_favorite": False}
            c.execute("INSERT OR REPLACE INTO resources(type, id, data) VALUES('projects', ?, ?)",
                      (inbox["id"], json.dumps(inbox)))
            self.set_meta("user", {"id": "local", "full_name": "Local", "inbox_project_id": inbox["id"],
                                   "start_day": 7, "next_week": 1, "lang": "en"}, conn=c)

    def apply_local(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Apply commands straight to the local database. All-or-nothing: a bad command raises
        ``ValueError`` and nothing is written."""
        with self.lock:
            with self._conn() as c:
                try:
                    out, orphans = self._apply_local(c, commands)
                except (KeyError, TypeError, AttributeError):
                    raise ValueError("That change is not in a form Omnia Tasks understands.") from None
            self._remove_files(orphans)
        return out

    def _apply_local(self, c: sqlite3.Connection, commands: list[dict[str, Any]]) -> tuple[list[dict], set[str]]:
        before = {(typ, rid): data for typ, rid, data in c.execute("SELECT type, id, data FROM resources")}
        state = self.base_state(c)
        files_before = _local_files(state)
        user = self.meta("user", {}, c) or {}
        start_day = int(user.get("start_day") or 7)
        inbox = user.get("inbox_project_id")
        log: list[tuple[str, str, str, str]] = []
        unlog: list[str] = []
        out = []
        for raw in commands:
            cmd = dict(raw)
            t, a = cmd["type"], dict(cmd.get("args") or {})
            cmd["args"] = a
            if t.endswith("_add") and not cmd.get("temp_id"):
                cmd["temp_id"] = localmode.new_id()
            if t == "item_move":
                for k in ("project_id", "section_id", "parent_id"):
                    if k in a and a[k] is None:
                        del a[k]
            _check_local(state, t, a, inbox, start_day, cmd.get("temp_id"))
            was_done = {iid for iid, x in state["items"].items() if x.get("checked")}
            old_due = (state["items"].get(a["id"]) or {}).get("due") if t == "item_update" else None
            if t in ("item_close", "item_complete"):
                it = state["items"][a["id"]]
                due = it.get("due") or {}
                now = _now_iso()
                nxt = localmode.next_due(due) if due.get("is_recurring") and due.get("string") else None
                if nxt:
                    log.append((it["id"], it["project_id"], now, json.dumps({**it, "checked": True, "completed_at": now})))
                    it["due"] = nxt
                    it["completed_count"] = int(it.get("completed_count") or 0) + 1
                    for d in _descendants(state["items"], it["id"]):
                        state["items"][d]["checked"] = False
                        state["items"][d]["completed_at"] = None
                else:
                    apply_command(state, cmd, start_day, inbox)
                    for iid, x in state["items"].items():
                        if x.get("checked") and iid not in was_done:
                            log.append((iid, x["project_id"], x.get("completed_at") or now, json.dumps(x)))
            else:
                apply_command(state, cmd, start_day, inbox)
                if t == "item_uncomplete":
                    unlog += [iid for iid in was_done if not state["items"][iid].get("checked")]
            if t in ("item_add", "item_update") and isinstance(a.get("due"), dict):
                it = state["items"][cmd["temp_id"] if t == "item_add" else a["id"]]
                if t == "item_add" and a["due"].get("date") and a["due"].get("end_date"):  # a duplicate ends when the original does
                    try:
                        it["due"]["end_date"] = datetime.strptime(str(a["due"]["end_date"]), "%Y-%m-%d").strftime("%Y-%m-%d")
                    except ValueError:
                        raise ValueError("Couldn't understand the end date.") from None
                if not a["due"].get("date"):
                    it["due"] = localmode.initial_due(a["due"], None, start_day) or None
                elif old_due and it["due"].get("is_recurring") and it["due"]["string"] == old_due.get("string") \
                        and old_due.get("end_date"):
                    it["due"]["end_date"] = old_due["end_date"]  # moved to another day, same series
            if t == "item_update":
                state["items"][a["id"]]["updated_at"] = _now_iso()
            out.append({"uuid": str(uuid.uuid4()), "type": t, "temp_id": cmd.get("temp_id")})
        # Labels named on tasks exist as label objects, like Todoist personal labels.
        known = {l.get("name", "").lower() for l in state["labels"].values()}
        for it in state["items"].values():
            for name in it.get("labels") or []:
                if name.lower() not in known:
                    lid = localmode.new_id()
                    state["labels"][lid] = {"id": lid, "name": name, "color": "charcoal", "is_favorite": False,
                                            "item_order": len(state["labels"]) + 1, "is_deleted": False}
                    known.add(name.lower())
        _drop_orphans(state)
        for table in state.values():
            for row in table.values():
                for k in [k for k in row if k.startswith("_")]:
                    row.pop(k, None)
                if isinstance(row.get("due"), dict):
                    for k in [k for k in row["due"] if k.startswith("_")]:
                        row["due"].pop(k, None)
        after = {(typ, rid): json.dumps(row) for typ in RESOURCE_TABLES for rid, row in state[typ].items()}
        gone = [k for k in before if k not in after]
        c.executemany("DELETE FROM resources WHERE type=? AND id=?", gone)
        c.executemany("INSERT INTO resources(type, id, data) VALUES(?,?,?) ON CONFLICT(type, id) "
                      "DO UPDATE SET data=excluded.data",
                      [(typ, rid, data) for (typ, rid), data in after.items() if before.get((typ, rid)) != data])
        c.executemany("INSERT INTO completed(item_id, project_id, completed_at, data) VALUES(?,?,?,?)", log)
        for iid in unlog:
            c.execute("DELETE FROM completed WHERE seq = (SELECT MAX(seq) FROM completed WHERE item_id=?)", (iid,))
        # Deleting a task deletes its history too.
        c.executemany("DELETE FROM completed WHERE item_id=?", [(rid,) for typ, rid in gone if typ == "items"])
        return out, files_before - _local_files(state)

    def _sweep_files(self) -> None:
        """Remove uploads that never became a comment (cancelled, or Hermes quit), once a day old."""
        folder = self.db_path.parent / "files"
        if not folder.is_dir():
            return
        used, limit = _local_files(self.base_state()), time.time() - 86400
        self._remove_files({d.name for d in folder.iterdir()
                            if FILE_ID.fullmatch(d.name) and d.name not in used and d.stat().st_mtime < limit})

    def _remove_files(self, ids: set[str]) -> None:
        """Delete attachments whose comment is gone. The database change is already committed."""
        for fid in ids:
            shutil.rmtree(self.db_path.parent / "files" / fid, ignore_errors=True)

    def completed_local(self, days: int, project_id: str = "") -> list[dict[str, Any]]:
        since = (datetime.now(timezone.utc).timestamp() - days * 86400)
        cutoff = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sql = "SELECT data, completed_at FROM completed WHERE completed_at >= ?"
        args: list[Any] = [cutoff]
        if project_id:
            sql += " AND project_id = ?"
            args.append(project_id)
        with self._conn(write=False) as c:
            rows = c.execute(sql + " ORDER BY completed_at DESC LIMIT 1001", args).fetchall()
        return [{**json.loads(d), "completed_at": at, "checked": True} for d, at in rows]

    def replace_all(self, state: dict[str, list[dict[str, Any]]], user: dict[str, Any]) -> dict[str, int]:
        """Local mode: replace everything with a snapshot (used by "copy from Todoist")."""
        counts = {}
        with self.lock, self._conn() as c:
            old_files = _local_files(self.base_state(c))
            c.execute("DELETE FROM resources")
            c.execute("DELETE FROM completed")
            active = {r["id"] for r in state.get("items") or [] if not r.get("is_deleted") and not r.get("checked")}
            for typ in ("projects", "sections", "labels", "filters", "items", "notes", "reminders"):
                rows = [r for r in state.get(typ) or [] if not r.get("is_deleted")
                        and (typ != "items" or r["id"] in active)
                        and (typ not in ("notes", "reminders") or r.get("item_id") in active)]
                clean = []
                for r in rows:
                    r = {k: v for k, v in r.items() if not k.startswith("_") and k not in ("responsible_uid", "assigned_by_uid")}
                    if isinstance(r.get("due"), dict):
                        r["due"] = {k: v for k, v in r["due"].items() if not k.startswith("_")}
                    clean.append(r)
                c.executemany("INSERT INTO resources(type, id, data) VALUES(?,?,?)",
                              [(typ, str(r["id"]), json.dumps(r)) for r in clean])
                counts[typ] = len(clean)
            safe = {k: v for k, v in (user or {}).items() if k in USER_KEYS}
            safe.setdefault("full_name", "Local")
            self.set_meta("user", safe, conn=c)
            old_files -= _local_files(self.base_state(c))
        self._remove_files(old_files)
        return counts

    # sync ------------------------------------------------------------------
    def sync(self, token: str, *, full: bool = False, transport=http_sync) -> dict[str, Any]:
        """Flush queued commands (batched) and pull changes. Thread-safe; skips if already running."""
        if self.mode == "local":
            return {"local": True}
        if not self.sync_lock.acquire(blocking=False):
            return {"skipped": True}
        self.status["syncing"] = True
        summary = {"sent": 0, "failed": 0, "full_sync": False}
        try:
            if full or self.meta("resource_types") != RESOURCE_TYPES:
                self.set_meta("sync_token", None)
                self.set_meta("resource_types", RESOURCE_TYPES)
            size, waiting = BATCH, set()
            while True:
                batch = _sendable(self.pending(), waiting)[:size]
                sync_token = self.meta("sync_token") or "*"
                form = {"sync_token": sync_token, "resource_types": json.dumps(RESOURCE_TYPES)}
                if batch:
                    form["commands"] = json.dumps([
                        {"type": c["type"], "uuid": c["uuid"], "args": c["args"],
                         **({"temp_id": c["temp_id"]} if c["temp_id"] else {})} for c in batch])
                try:
                    resp = transport(token, form)
                except RequestRefused as exc:
                    if sync_token != "*":  # the saved position may be what was refused: start from the beginning
                        self.set_meta("sync_token", None)
                        continue
                    if not batch:
                        raise
                    if size > 1:  # one change spoils the batch: send them one by one to find it
                        size = 1
                        continue
                    with self.lock, self._conn() as c:
                        self._refuse(c, batch[0], str(exc))
                    self.set_meta("sync_token", None)
                    summary["failed"] += 1
                    continue
                need_full = self._apply_response(resp, batch, summary)
                summary["full_sync"] = summary["full_sync"] or bool(resp.get("full_sync"))
                left = self.pending()
                waiting |= {c["uuid"] for c in left} & {c["uuid"] for c in batch}  # not again in this sync
                if need_full:
                    self.set_meta("sync_token", None)
                    continue
                if not _sendable(left, waiting):
                    if left:
                        raise NetworkError("Todoist did not confirm every change. Those are kept and will be sent again.")
                    break
            self.retry_at, self.failures = 0.0, 0
            self.status.update(online=True, error=None)
            self.set_meta("last_sync", _now_iso())
            return summary
        except (AuthError, NetworkError) as exc:
            self.failures += 1
            self.retry_at = time.monotonic() + min(AUTO_SYNC_SECONDS * 2 ** min(self.failures, 6), 900)
            self.status.update(online=False, error=str(exc))
            raise
        finally:
            self.status["syncing"] = False
            self.sync_lock.release()

    def _places_changed(self, c: sqlite3.Connection, resp: dict[str, Any]) -> bool:
        """Whether a project or section was archived, deleted, restored or shared somewhere else. Todoist then
        sends only that row, not the tasks inside it, so the whole list has to be fetched again."""
        ours = set((self.meta("temp_id_mapping", {}, c) or {}).values())
        for typ in ("projects", "sections"):
            for row in resp.get(typ) or []:
                rid = str(row.get("id"))
                known = c.execute("SELECT 1 FROM resources WHERE type=? AND id=?", (typ, rid)).fetchone() is not None
                gone = bool(row.get("is_deleted") or row.get("is_archived"))
                if known == gone and rid not in (ours if not gone else ()):
                    return True
        return False

    def _apply_response(self, resp: dict[str, Any], batch: list[dict], summary: dict) -> bool:
        need_full = False
        with self.lock, self._conn() as c:
            mapping = resp.get("temp_id_mapping") or {}
            status = resp.get("sync_status") or {}
            held: set[str] = set()  # new things Todoist could not create yet
            for i, cmd in enumerate(batch):
                st = status.get(cmd["uuid"])
                if st != "ok" and _ids_in(cmd["args"]) & held:
                    st = None  # refused only because of that: it waits too
                if st == "ok":
                    c.execute("DELETE FROM queue WHERE uuid=?", (cmd["uuid"],))
                    summary["sent"] += 1
                elif st is None or (isinstance(st, dict) and int(st.get("http_code") or 0) in _TEMPORARY):
                    if cmd["temp_id"]:
                        held.add(cmd["temp_id"])
                    left = cmd["args"]
                    if cmd["type"] == "item_update":  # a later edit already went through: don't undo it on retry
                        newer = {k for x in batch[i + 1:] if x["type"] == "item_update" and x["args"].get("id") == left.get("id")
                                 and status.get(x["uuid"]) == "ok" for k in x["args"]} - {"id"}
                        left = {k: v for k, v in left.items() if k not in newer}
                    if left.keys() == {"id"} and cmd["type"] == "item_update":
                        c.execute("DELETE FROM queue WHERE uuid=?", (cmd["uuid"],))
                        summary["sent"] += 1
                    else:
                        c.execute("UPDATE queue SET attempts=attempts+1, args=? WHERE uuid=?", (json.dumps(left), cmd["uuid"]))
                else:
                    msg = st.get("error") if isinstance(st, dict) else str(st)
                    self._refuse(c, cmd, str(msg))
                    summary["failed"] += 1
                    need_full = True
            if mapping:
                for seq, args, temp in c.execute("SELECT seq, args, temp_id FROM queue").fetchall():
                    new_args = json.dumps(_remap_ids(json.loads(args), mapping))
                    c.execute("UPDATE queue SET args=?, temp_id=? WHERE seq=?", (new_args, temp, seq))
                prev = self.meta("temp_id_mapping", {}, c) or {}
                prev.update(mapping)
                self.set_meta("temp_id_mapping", dict(list(prev.items())[-500:]), conn=c)
            if not resp.get("full_sync") and self._places_changed(c, resp):
                need_full = True
            if resp.get("full_sync"):
                types = [t for t in RESOURCE_TABLES if t in resp]
                c.executemany("DELETE FROM resources WHERE type=?", [(t,) for t in types])
            for typ in RESOURCE_TABLES:
                for row in resp.get(typ) or []:
                    rid = f"{row.get('project_id')}:{row.get('user_id')}" if typ == "collaborator_states" else str(row.get("id"))
                    if typ == "collaborator_states":
                        row = {**row, "id": rid}
                    if (row.get("is_deleted") or (typ in ("projects", "sections") and row.get("is_archived"))
                            or (typ == "collaborator_states" and row.get("state") == "deleted")):
                        c.execute("DELETE FROM resources WHERE type=? AND id=?", (typ, rid))
                        continue
                    c.execute("INSERT INTO resources(type, id, data) VALUES(?,?,?) ON CONFLICT(type, id) "
                              "DO UPDATE SET data=excluded.data", (typ, rid, json.dumps(row)))
            if typ_user := resp.get("user"):
                safe = {k: v for k, v in typ_user.items() if k in USER_KEYS}
                current = self.meta("user", {}, c) or {}
                current.update(safe)
                self.set_meta("user", current, conn=c)
            if resp.get("sync_token"):
                self.set_meta("sync_token", resp["sync_token"], conn=c)
            # Drop completed items older than 2 days to keep the cache bounded.
            cutoff = time.time() - 2 * 86400
            for rid, data in c.execute("SELECT id, data FROM resources WHERE type='items'").fetchall():
                row = json.loads(data)
                if row.get("checked") and row.get("completed_at"):
                    try:
                        ts = datetime.fromisoformat(row["completed_at"].replace("Z", "+00:00")).timestamp()
                    except ValueError:
                        continue
                    if ts < cutoff:
                        c.execute("DELETE FROM resources WHERE type='items' AND id=?", (rid,))
        return need_full


# --------------------------------------------------------------------------- engine

_STORES: dict[str, Store] = {}
_STORES_LOCK = threading.Lock()


def todoist_synced() -> bool:
    """Whether this home already has a Todoist-mode cache that has synced at least once."""
    path = localmode.data_dir(hermes_home()) / "cache.sqlite"
    if not path.exists():
        return False
    try:
        conn = sqlite3.connect(path, timeout=5)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='sync_token'").fetchone()
        finally:
            conn.close()
        return bool(row and json.loads(row[0]))
    except sqlite3.Error:
        return False


def current_mode() -> str:
    return localmode.resolve_mode(hermes_home())


def get_store(mode: Optional[str] = None) -> Store:
    mode = mode or current_mode()
    name = "local.sqlite" if mode == "local" else "cache.sqlite"
    path = localmode.data_dir(hermes_home()) / name
    key = f"{path}|{mode}"
    with _STORES_LOCK:
        if key not in _STORES:
            _STORES[key] = Store(path, mode)
        return _STORES[key]


def sync_in_background(store: Store, token: str) -> None:
    def run() -> None:
        try:
            store.sync(token)
        except Exception:
            pass  # status already recorded on the store
    threading.Thread(target=run, name="omnia-tasks-sync", daemon=True).start()


def maybe_auto_sync(store: Store, token: Optional[str]) -> None:
    if not token or store.mode == "local" or time.monotonic() < store.retry_at:
        return
    last = store.meta("last_sync")
    stale = True
    if last:
        try:
            stale = (datetime.now(timezone.utc) - datetime.fromisoformat(last.replace("Z", "+00:00"))).total_seconds() > AUTO_SYNC_SECONDS
        except ValueError:
            stale = True
    if stale or store.pending():
        sync_in_background(store, token)
