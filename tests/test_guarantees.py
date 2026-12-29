"""What the README promises: no lost tasks, no surprise sync, honest repeats, private files."""
import base64
import os
import stat
import subprocess
import sys
import types
import urllib.error
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

from omnia_tasks import local as L  # noqa: E402
from omnia_tasks import store as S  # noqa: E402
from omnia_tasks.nlp import parse_quick_add, resolve_date  # noqa: E402
from omnia_tasks.store import Store  # noqa: E402

TUE = date(2026, 12, 29)


@pytest.fixture
def s(tmp_path):
    return Store(tmp_path / "d" / "local.sqlite", "local")


@pytest.fixture
def client(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from omnia_tasks import api
    S._STORES.clear()
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def add(s, content="t", **args):
    return s.enqueue([{"type": "item_add", "args": {"content": content, **args}}])[0]["temp_id"]


def items(s):
    return {i["id"]: i for i in s.view_state()["items"]}


# ----------------------------------------------------------------- several processes, one file

def test_two_processes_never_lose_a_task(tmp_path):
    db = tmp_path / "d" / "local.sqlite"
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from omnia_tasks.store import Store\n"
            "s = Store(Path(sys.argv[2]), 'local')\n"
            "for i in range(40): s.enqueue([{'type': 'item_add', 'args': {'content': f'{sys.argv[3]}{i}'}}])\n")
    procs = [subprocess.Popen([sys.executable, "-c", code, str(ROOT / "dashboard"), str(db), n], stderr=subprocess.PIPE)
             for n in ("a", "b", "c")]
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err.decode()
    assert len(items(Store(db, "local"))) == 120


# ----------------------------------------------------------------- sync only when chosen, key only from Hermes

def fake_hermes(monkeypatch, get_secret):
    mod = types.ModuleType("agent.secret_scope")
    mod.get_secret = get_secret
    monkeypatch.setitem(sys.modules, "agent", types.ModuleType("agent"))
    monkeypatch.setitem(sys.modules, "agent.secret_scope", mod)


def test_a_token_alone_never_starts_sync(client, monkeypatch):
    from omnia_tasks import api
    monkeypatch.setenv("TODOIST_API_KEY", "fake")
    called = []
    monkeypatch.setattr(api, "sync_in_background", lambda *a: called.append(a))
    monkeypatch.setattr(S, "sync_in_background", lambda *a: called.append(a))
    st = client.get("/state").json()
    assert st["mode"] == "local" and st["has_token"] is True
    client.post("/quick", json={"text": "private thing"})
    assert client.post("/sync", json={}).json()["local"] is True
    assert called == []
    assert client.post("/settings", json={"mode": "todoist"}).json()["mode"] == "todoist"
    assert len(called) == 1


def test_token_comes_only_from_hermes_secret_lookup(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".hermes").mkdir()
    for env in (tmp_path / ".env", tmp_path / ".hermes" / ".env"):
        env.write_text("TODOIST_API_KEY=other-profile\n")
    assert S.resolve_token() is None
    monkeypatch.setenv("TODOIST_API_KEY", "process-env-of-another-profile")
    fake_hermes(monkeypatch, lambda name, default=None: None)
    assert S.resolve_token() is None

    def unscoped(name, default=None):
        raise RuntimeError("no profile scope")
    fake_hermes(monkeypatch, unscoped)
    assert S.resolve_token() is None
    fake_hermes(monkeypatch, lambda name, default=None: " mine " if name == "TODOIST_API_KEY" else None)
    assert S.resolve_token() == "mine"


# ----------------------------------------------------------------- repeating dates

def walk(string, today, n):
    due, out = L.initial_due({"string": string}, today), []
    while due and len(out) < n:
        out.append(due["date"])
        due = L.next_due(due, date.fromisoformat(due["date"][:10]))
    return out


def test_monthly_returns_to_the_31st():
    assert walk("every month", date(2027, 1, 31), 4) == ["2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30"]
    assert walk("every year", date(2028, 2, 29), 5)[-1] == "2032-02-29"


def test_until_ends_the_series():
    assert walk("every day until jan 1", TUE, 9) == ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01"]
    assert walk("every day starting jan 5 until jan 6 at 9am", TUE, 9) == ["2027-01-05T09:00:00", "2027-01-06T09:00:00"]
    assert walk("every monday from jan 5", TUE, 2) == ["2027-01-11", "2027-01-18"]
    # copied from Todoist: only the text is known
    assert L.next_due({"date": "2027-01-10", "string": "every day until jan 10", "is_recurring": True}, date(2027, 1, 10)) is None


def test_finished_series_completes_the_task(s):
    today = date.today().isoformat()
    tid = add(s, due={"string": f"every day until {today}"})
    assert items(s)[tid]["due"]["date"] == today
    s.enqueue([{"type": "item_close", "args": {"id": tid}}])
    assert items(s)[tid]["checked"] is True


def test_rescheduling_keeps_the_end(s):
    tid = add(s, due={"string": "every day until 2099-01-10"})
    due = items(s)[tid]["due"]
    s.enqueue([{"type": "item_update", "args": {"id": tid, "due": {"date": "2098-01-01", "string": due["string"], "is_recurring": True}}}])
    assert items(s)[tid]["due"]["end_date"] == "2099-01-10"


@pytest.mark.parametrize("bad", ["every 0 days", "every 99999 years", "every 45", "every feb 31", "every day for 2 weeks",
                                 "every day until blorp", "every day starting jan 9 until jan 3 2027", "in 99999999999 days"])
def test_dates_it_cannot_honor_are_refused(s, bad):
    assert L.check_due_arg({"string": bad}, 7, TUE)
    with pytest.raises(ValueError):
        add(s, due={"string": bad})
    assert items(s) == {}


def test_a_duplicate_keeps_its_day_and_end(s):
    due = {"date": "2098-12-31", "string": "every day until 2099-01-10", "is_recurring": True, "end_date": "2099-01-10"}
    tid = add(s, due=due)
    got = items(s)[tid]["due"]
    assert (got["date"], got["end_date"]) == ("2098-12-31", "2099-01-10")
    with pytest.raises(ValueError):
        add(s, due={**due, "end_date": "soon"})


@pytest.mark.parametrize("bad", ["every 45", "every 0 days"])
def test_preview_does_not_promise_a_refused_date(bad):
    assert resolve_date(bad, TUE) is None


def test_quick_add_reads_the_bounds():
    p = parse_quick_add("Water plants every day until jan 10 @home", [], [], today=TUE)
    assert p["content"] == "Water plants" and p["due_string"] == "every day until jan 10"
    p = parse_quick_add("Standup every monday from jan 5 until mar 1 at 9am", [], [], today=TUE)
    assert p["content"] == "Standup" and p["due"] == {"date": "2027-01-11", "is_recurring": True, "datetime": "2027-01-11T09:00:00"}
    p = parse_quick_add("Read tomorrow until page 9", [], [], today=TUE)
    assert p["due_string"] == "tomorrow" and p["content"] == "Read until page 9"


def test_saved_date_matches_the_preview(client):
    preview = client.post("/parse", json={"text": "x next week"}).json()["due"]["date"]
    r = client.post("/quick", json={"text": "x next week"}).json()
    assert r["state"]["items"][0]["due"]["date"] == preview == resolve_date("next week", start_day=7)["date"]


# ----------------------------------------------------------------- no hidden or stranded tasks

@pytest.mark.parametrize("cmd", [
    {"type": "item_add", "args": {"content": "x", "project_id": "gone"}},
    {"type": "item_add", "args": {"content": "x", "parent_id": "gone"}},
    {"type": "item_add", "args": {"content": "  "}},
    {"type": "item_add", "args": {"content": "x", "priority": 9}},
    {"type": "item_add", "args": {"content": "x", "labels": [1]}},
    {"type": "item_add", "args": {"content": "x", "due": "tomorrow"}},
    {"type": "item_add", "args": {"content": "x", "project_id": ["p"]}},
    {"type": "item_update", "args": {}},
    {"type": "item_reorder", "args": {"items": 4}},
    {"type": "note_add", "args": {"content": "x"}},
    {"type": "section_add", "args": {"name": "x"}},
    {"type": "project_update", "args": {"id": "gone", "name": "x"}},
    {"type": "project_delete", "args": {"id": L.LOCAL_INBOX_ID}},
])
def test_bad_changes_are_refused_whole(client, cmd):
    r = client.post("/commands", json={"commands": [{"type": "item_add", "args": {"content": "first"}}, cmd]})
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    assert client.get("/state").json()["items"] == []


def test_nothing_moves_inside_itself(s):
    a = s.enqueue([{"type": "project_add", "args": {"name": "A"}}])[0]["temp_id"]
    b = s.enqueue([{"type": "project_add", "args": {"name": "B", "parent_id": a}}])[0]["temp_id"]
    with pytest.raises(ValueError, match="inside itself"):
        s.enqueue([{"type": "project_move", "args": {"id": a, "parent_id": b}}])
    t = add(s)
    u = add(s, parent_id=t)
    with pytest.raises(ValueError, match="inside itself"):
        s.enqueue([{"type": "item_move", "args": {"id": t, "parent_id": u}}])


def test_optimistic_replay_survives_a_cycle(tmp_path):
    t = Store(tmp_path / "d" / "cache.sqlite")
    with t._conn() as c:
        for i, p in (("a", "b"), ("b", "a")):
            c.execute("INSERT INTO resources VALUES('items', ?, ?)", (i, '{"id": "%s", "parent_id": "%s"}' % (i, p)))
    t.enqueue([{"type": "item_close", "args": {"id": "a"}}, {"type": "item_uncomplete", "args": {"id": "a"}}])
    assert len(t.view_state()["items"]) == 2


def test_reopening_a_subtask_reopens_its_parent(s):
    p = add(s, "p")
    c = add(s, "c", parent_id=p)
    s.enqueue([{"type": "item_close", "args": {"id": p}}])
    assert len(s.completed_local(7)) == 2
    s.enqueue([{"type": "item_uncomplete", "args": {"id": c}}])
    assert not items(s)[p]["checked"] and not items(s)[c]["checked"] and s.completed_local(7) == []


def test_edit_with_a_temporary_id_reaches_the_real_task(tmp_path):
    t = Store(tmp_path / "d" / "cache.sqlite")
    t.set_meta("temp_id_mapping", {"tmp": "real"})
    t.enqueue([{"type": "item_update", "args": {"id": "tmp", "content": "tmp"}}])
    assert t.pending()[0]["args"] == {"id": "real", "content": "tmp"}  # typed text is never rewritten


# ----------------------------------------------------------------- deleting means deleting

def test_delete_removes_comments_files_reminders_and_history(client, tmp_path):
    files = L.data_dir(tmp_path) / "files"

    def cmd(t, **args):
        r = client.post("/commands", json={"commands": [{"type": t, "args": args}]})
        assert r.status_code == 200, r.text
        return r.json()["queued"][0]["temp_id"]
    pid = cmd("project_add", name="P")
    tid = cmd("item_add", content="secret", project_id=pid)
    kid = cmd("item_add", content="kid", project_id=pid, parent_id=tid)
    cmd("section_add", name="S", project_id=pid)
    cmd("reminder_add", item_id=tid, type="absolute", due={"string": "tomorrow 9am"})
    ids = []
    for _ in range(2):
        att = client.post("/upload", json={"file_name": "a.txt", "data_base64": base64.b64encode(b"x").decode()}).json()["file_attachment"]
        ids.append((att["local_file_id"], cmd("note_add", item_id=tid, content="c", file_attachment=att)))
    cmd("note_delete", id=ids[0][1])
    assert [p.name for p in files.iterdir()] == [ids[1][0]]
    cmd("item_close", id=kid)
    assert len(client.get("/completed").json()["items"]) == 1
    cmd("project_delete", id=pid)
    st = client.get("/state").json()
    assert not any(st[k] for k in ("items", "notes", "reminders", "sections")) and list(files.iterdir()) == []
    assert client.get("/completed").json()["items"] == []


def test_a_forged_file_id_cannot_delete_other_folders(client, tmp_path):
    keep = L.data_dir(tmp_path) / "keep"
    client.get("/state")
    keep.mkdir()
    add_ = client.post("/quick", json={"text": "x"}).json()["temp_id"]
    n = client.post("/commands", json={"commands": [{"type": "note_add", "args": {
        "item_id": add_, "content": "", "file_attachment": {"local_file_id": "../keep"}}}]}).json()["queued"][0]["temp_id"]
    assert client.post("/commands", json={"commands": [{"type": "note_delete", "args": {"id": n}}]}).status_code == 200
    assert keep.is_dir()


def test_reminders_that_could_never_fire_are_refused(s):
    t = add(s)
    for due in ({"string": "blorp"}, {"string": "every day 9am"}, None):
        with pytest.raises(ValueError):
            s.enqueue([{"type": "reminder_add", "args": {"item_id": t, "type": "absolute", "due": due}}])


# ----------------------------------------------------------------- files

@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_files_are_owner_only_under_a_loose_umask(client, tmp_path):
    old = os.umask(0o002)
    try:
        client.post("/upload", json={"file_name": "a.txt", "data_base64": "aGk="})
        client.post("/settings", json={"mode": "local"})
        client.post("/quick", json={"text": "x"})
    finally:
        os.umask(old)
    paths = [L.data_dir(tmp_path), *L.data_dir(tmp_path).rglob("*")]
    assert len(paths) >= 5
    assert [p for p in paths if stat.S_IMODE(p.stat().st_mode) & 0o077] == []


@pytest.mark.parametrize("name", ["con.txt", "a" * 180 + ".pdf", "../x", "...", "a:b?.txt", "nul"])
def test_attachment_names_work_everywhere(client, name):
    att = client.post("/upload", json={"file_name": name, "data_base64": "aGk="}).json()["file_attachment"]
    got = client.get(f"/files/{att['local_file_id']}").json()
    assert base64.b64decode(got["data_base64"]) == b"hi" and len(got["file_name"]) <= 70
    assert got["file_name"].split(".")[0].lower() not in ("con", "nul")


# ----------------------------------------------------------------- quick add reads a repeating date whole, or not at all

@pytest.mark.parametrize("text, content, due, day", [
    ("Renew passport every jan 5", "Renew passport", "every jan 5", "2027-01-05"),
    ("Water every! 3 days", "Water", "every! 3 days", "2026-12-29"),
    ("Pay rent every last day", "Pay rent", "every last day", "2026-12-31"),
    ("Gym every mon, fri", "Gym", "every mon, fri", "2027-01-01"),
    ("Gym every mon and fri @health", "Gym", "every mon and fri", "2027-01-01"),
    ("Backup every 2 weeks", "Backup", "every 2 weeks", "2026-12-29"),
    ("Report every 15th at 9am", "Report", "every 15th at 9am", "2027-01-15"),
])
def test_quick_add_repeats(text, content, due, day):
    p = parse_quick_add(text, [], [], today=TUE)
    assert (p["content"], p["due_string"], p["due"]["date"], p["due"]["is_recurring"]) == (content, due, day, True)


@pytest.mark.parametrize("text", ["Team every 3rd tuesday", "Pills every day for 2 weeks", "Email every customer",
                                  "Check every 3 customers", "Sync every hour", "Meet every other tuesday friday"])
def test_quick_add_never_guesses_at_a_repeat(text):
    p = parse_quick_add(text, [], [], today=TUE)
    assert p["due_string"] is None and p["content"] == text


def test_editing_reads_only_the_changed_part():
    old = "Review friday notes"
    assert parse_quick_add(old, [], [], today=TUE, original=old)["content"] == old
    p = parse_quick_add(old + " tomorrow p1", [], [], today=TUE, original=old)
    assert (p["content"], p["due_string"], p["priority"]) == (old, "tomorrow", 4)
    p = parse_quick_add("Call " + old, [], [], today=TUE, original=old)
    assert p["content"] == "Call " + old and p["due_string"] is None


def test_times_in_repeats_are_kept_or_refused(s):
    assert L.initial_due({"string": "every day at 9"}, TUE)["date"] == "2026-12-29T09:00:00"
    for bad in ("every day at 25:00", "every day at 13pm"):
        with pytest.raises(L.RecurrenceError):
            L.initial_due({"string": bad}, TUE)


def test_until_is_read_from_the_start_date():
    due = L.initial_due({"string": "every day starting jan 5 until dec 30"}, TUE)
    assert due["date"] == "2027-01-05" and due["end_date"] == "2027-12-30"


@pytest.mark.skipif(not hasattr(__import__("time"), "tzset"), reason="needs tzset")
def test_fixed_time_zone_tasks_step_the_local_day(monkeypatch):
    import time
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        # Monday Jan 4 9pm in New York is Tuesday 02:00 UTC.
        due = {"date": "2027-01-05T02:00:00Z", "string": "every mon 9pm", "is_recurring": True, "timezone": "America/New_York"}
        assert L.next_due(due, date(2027, 1, 4))["date"] == "2027-01-12T02:00:00Z"
    finally:
        monkeypatch.undo()
        time.tzset()


# ----------------------------------------------------------------- Todoist: nothing typed is ever thrown away

@pytest.fixture
def cloud(tmp_path):
    return Store(tmp_path / "d" / "cache.sqlite")


def reply(form, status):
    cmds = S.json.loads(form.get("commands", "[]"))
    return {"sync_token": "t", "full_sync": False, "temp_id_mapping": {}, "sync_status": {c["uuid"]: status(c) for c in cmds}}


def test_refused_changes_keep_their_text_and_can_be_retried(cloud):
    cloud.enqueue([{"type": "project_add", "temp_id": "p1", "args": {"name": "Trip"}},
                   {"type": "item_add", "temp_id": "i1", "args": {"content": "Long thought", "description": "more", "project_id": "p1"}}])
    cloud.sync("tok", transport=lambda tok, form: reply(form, lambda c: {"error": "nope", "http_code": 400}))
    assert cloud.pending() == []
    assert [e["text"] for e in cloud.recent_errors()] == ["Long thought\nmore", "Trip"]
    assert cloud.retry_errors() == 2 and cloud.recent_errors() == []
    assert [(c["type"], c["temp_id"]) for c in cloud.pending()] == [("project_add", "p1"), ("item_add", "i1")]


def test_temporary_failures_stay_queued_without_hammering(cloud):
    cloud.enqueue([{"type": "item_add", "args": {"content": "x"}}])
    for answer in (lambda c: {"error": "busy", "http_code": 503}, None):
        calls = []

        def transport(tok, form):
            calls.append(1)
            return reply(form, answer) if answer else {"sync_token": "t"}
        with pytest.raises(S.NetworkError):
            cloud.sync("tok", transport=transport)
        assert len(calls) == 1 and len(cloud.pending()) == 1 and cloud.recent_errors() == []
    assert cloud.retry_at > S.time.monotonic() + 5 and cloud.status["online"] is False


def test_one_bad_change_does_not_block_the_rest(cloud):
    cloud.enqueue([{"type": "item_add", "args": {"content": c}} for c in ("a", "BAD", "b")])

    def transport(tok, form):
        if "BAD" in form.get("commands", ""):
            raise S.RequestRefused("Todoist HTTP 400")
        return reply(form, lambda c: "ok")
    cloud.sync("tok", transport=transport)
    assert cloud.pending() == [] and [e["text"] for e in cloud.recent_errors()] == ["BAD"]


def test_the_token_never_follows_a_redirect():
    import http.server
    import threading
    import urllib.request
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{self.server.server_port}/elsewhere")
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError):
            S._OPENER.open(urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/a", headers={"Authorization": "Bearer x"}), timeout=5)
    finally:
        srv.shutdown()
        srv.server_close()
    assert seen == ["/a"]


# ----------------------------------------------------------------- windows, sections, labels, files

def test_a_window_showing_the_other_mode_cannot_change_tasks(client):
    body = {"commands": [{"type": "item_add", "args": {"content": "x"}}], "mode": "todoist"}
    assert client.post("/commands", json=body).status_code == 409
    assert client.post("/quick", json={"text": "x", "mode": "todoist"}).status_code == 409
    assert client.get("/state").json()["items"] == []
    assert client.post("/commands", json={**body, "mode": "local"}).status_code == 200


def test_deleting_a_section_takes_its_subtasks(s):
    p = s.enqueue([{"type": "project_add", "args": {"name": "P"}}])[0]["temp_id"]
    sec = s.enqueue([{"type": "section_add", "args": {"name": "S", "project_id": p}}])[0]["temp_id"]
    t = add(s, "parent", project_id=p, section_id=sec)
    kid = add(s, "kid", project_id=p, parent_id=t)
    assert items(s)[kid]["section_id"] == sec
    s.enqueue([{"type": "section_delete", "args": {"id": sec}}])
    assert items(s) == {}


@pytest.mark.parametrize("cmd", [
    {"type": "label_add", "args": {"name": "HOME"}},
    {"type": "project_add", "args": {"name": " "}},
    {"type": "item_add", "args": {"content": "x", "child_order": "z"}},
    {"type": "project_update", "args": {"id": L.LOCAL_INBOX_ID, "parent_id": L.LOCAL_INBOX_ID}},
])
def test_more_changes_that_would_do_harm_are_refused(s, cmd):
    s.enqueue([{"type": "label_add", "args": {"name": "home"}}])
    with pytest.raises(ValueError):
        s.enqueue([cmd])


def test_a_null_move_target_does_not_strand_a_task(s):
    t = add(s)
    with pytest.raises(ValueError):
        s.enqueue([{"type": "item_move", "args": {"id": t, "project_id": None}}])
    assert items(s)[t]["project_id"] == L.LOCAL_INBOX_ID


def test_copied_tasks_with_an_unknown_rule_can_still_be_moved(s):
    t = add(s)
    with s._conn() as c:
        row = {**items(s)[t], "due": {"date": "2026-12-28", "string": "every 3rd tuesday", "is_recurring": True}}
        c.execute("UPDATE resources SET data=? WHERE id=?", (S.json.dumps(row), t))
    s.enqueue([{"type": "item_update", "args": {"id": t, "due": {"date": "2026-12-30", "string": "every 3rd tuesday", "is_recurring": True}}}])
    assert items(s)[t]["due"]["date"] == "2026-12-30"


def test_abandoned_uploads_are_swept_after_a_day(client, tmp_path):
    ids = [client.post("/upload", json={"file_name": "a.txt", "data_base64": "aGk="}).json()["file_attachment"]["local_file_id"] for _ in range(2)]
    files = L.data_dir(tmp_path) / "files"
    os.utime(files / ids[0], (1, 1))
    Store(L.data_dir(tmp_path) / "local.sqlite", "local")
    assert [p.name for p in files.iterdir()] == [ids[1]]


# ----------------------------------------------------------------- second review

@pytest.mark.parametrize("old, new", [("Monday notes", "My Monday notes"), ("Friday review", "For Friday review"),
                                      ("Review friday notes", "Reviewed friday notes!"), ("Call friday, ok", "Call Friday ok now")])
def test_editing_a_name_never_reads_its_old_date(old, new):
    p = parse_quick_add(new, [], [], today=TUE, original=old)
    assert p["content"] == new and p["due_string"] is None


@pytest.mark.parametrize("text, content, due", [
    ("Meditate every day 10 minutes", "Meditate 10 minutes", "every day"),
    ("Standup every weekday 15 min", "Standup 15 min", "every weekday"),
    ("Run every morning 5 km", "Run 5 km", "every morning"),
    ("Pay rent every month first thing", "Pay rent first thing", "every month"),
    ("Renew every jan 5 passport", "Renew passport", "every jan 5"),
    ("Clean every friday and sort mail", "Clean and sort mail", "every friday"),
    ("Make every hour count tomorrow", "Make every hour count", "tomorrow"),
    ("Review every week's notes tomorrow", "Review every week's notes", "tomorrow"),
    ("Sort every March photo tomorrow", "Sort every March photo", "tomorrow"),
    ("Email every customer friday", "Email every customer", "friday"),
])
def test_ordinary_words_around_every(text, content, due):
    p = parse_quick_add(text, [], [], today=TUE)
    assert (p["content"], p["due_string"]) == (content, due)


@pytest.mark.parametrize("text", ["Team every 3rd tuesday 3pm", "Pay every month on the 3rd friday", "Gym every mon at 25:00",
                                  "Pills every day until blorp", "Pills every last friday of the month", "Team every first monday"])
def test_no_date_is_taken_from_inside_a_rule_it_cannot_keep(text):
    p = parse_quick_add(text, [], [], today=TUE)
    assert p["due_string"] is None and p["content"] == text


def test_fixed_zone_uses_the_tasks_own_zone():
    zoneinfo = pytest.importorskip("zoneinfo")
    try:
        zoneinfo.ZoneInfo("Asia/Tokyo")
    except zoneinfo.ZoneInfoNotFoundError:
        pytest.skip("no zone data on this system")
    # Monday Jan 4 in Tokyo 08:00 is Sunday 23:00 UTC.
    due = {"date": "2027-01-03T23:00:00Z", "string": "every mon 8am", "is_recurring": True, "timezone": "Asia/Tokyo"}
    assert L.next_due(due, date(2027, 1, 4))["date"] == "2027-01-10T23:00:00Z"


def test_a_waiting_change_holds_back_only_what_depends_on_it(cloud):
    cloud.enqueue([{"type": "project_add", "temp_id": "p", "args": {"name": "BUSY"}},
                   {"type": "item_add", "temp_id": "kid", "args": {"content": "kid", "project_id": "p"}},
                   {"type": "note_add", "args": {"content": "note", "item_id": "kid"}},
                   {"type": "item_add", "args": {"content": "BAD"}},
                   {"type": "item_add", "args": {"content": "good"}}])
    seen = []

    def transport(tok, form):
        text = form.get("commands", "")
        if "BAD" in text:
            raise S.RequestRefused("400")
        seen.extend(c["args"].get("content") for c in S.json.loads(text or "[]"))
        return reply(form, lambda c: {"error": "busy", "http_code": 503} if c["args"].get("name") else "ok")
    with pytest.raises(S.NetworkError):
        cloud.sync("tok", transport=transport)
    assert "good" in seen and "kid" not in seen and "note" not in seen
    assert [c["type"] for c in cloud.pending()] == ["project_add", "item_add", "note_add"]
    assert [e["text"] for e in cloud.recent_errors()] == ["BAD"]


def test_a_refused_sync_position_costs_no_change(cloud):
    cloud.set_meta("sync_token", "stale")
    cloud.set_meta("resource_types", S.RESOURCE_TYPES)
    cloud.enqueue([{"type": "item_add", "args": {"content": "fine"}}])

    def transport(tok, form):
        if form["sync_token"] == "stale":
            raise S.RequestRefused("400")
        return reply(form, lambda c: "ok")
    assert cloud.sync("tok", transport=transport)["sent"] == 1 and cloud.recent_errors() == []


def test_two_processes_record_a_refusal_once(cloud, tmp_path):
    cloud.enqueue([{"type": "item_add", "args": {"content": "x"}}])
    other = Store(tmp_path / "d" / "cache.sqlite")

    def transport(tok, form):
        if transport.first:
            transport.first = False
            other.sync("tok", transport=transport)
        return reply(form, lambda c: {"error": "nope", "http_code": 400})
    transport.first = True
    cloud.sync("tok", transport=transport)
    assert len(cloud.recent_errors()) == 1


def test_a_cut_off_answer_counts_as_offline(monkeypatch):
    import http.client

    def cut(*a, **k):
        raise http.client.IncompleteRead(b"")
    monkeypatch.setattr(S._OPENER, "open", cut)
    with pytest.raises(S.NetworkError):
        S.http_sync("tok", {"sync_token": "*"})


# ----------------------------------------------------------------- third review

def busy_once(match):
    left = [1]

    def status(c):
        if left and match(c):
            left.clear()
            return {"error": "busy", "http_code": 503}
        return "ok"
    return status


def drain(cloud, transport):
    for _ in range(5):
        try:
            cloud.sync("tok", transport=transport)
        except S.NetworkError:
            pass
        if not cloud.pending():
            return


@pytest.mark.parametrize("late", [{"type": "section_delete", "args": {"id": "S"}}, {"type": "item_delete", "args": {"id": "PARENT"}},
                                  {"type": "item_close", "args": {"id": "PARENT"}}, {"type": "item_reorder", "args": {"items": []}}])
def test_nothing_risky_overtakes_a_waiting_move(cloud, late):
    cloud.enqueue([{"type": "item_move", "args": {"id": "X", "project_id": "P"}}])
    status, done = busy_once(lambda c: c["type"] == "item_move"), []

    def transport(tok, form):
        if len(cloud.pending()) == 1 and not done and not transport.late:
            transport.late = True
            cloud.enqueue([late])  # the user acts while the request is on its way
        out = reply(form, status)
        done.extend(c["type"] for c in S.json.loads(form.get("commands", "[]")) if out["sync_status"][c["uuid"]] == "ok")
        return out
    transport.late = False
    drain(cloud, transport)
    assert done == ["item_move", late["type"]]


def test_a_retried_edit_does_not_undo_a_newer_one(cloud):
    cloud.enqueue([{"type": "item_update", "args": {"id": "X", "content": "old", "priority": 4}},
                   {"type": "item_update", "args": {"id": "X", "content": "new"}}])
    status, server = busy_once(lambda c: c["args"].get("content") == "old"), {}

    def transport(tok, form):
        out = reply(form, status)
        for c in S.json.loads(form.get("commands", "[]")):
            if out["sync_status"][c["uuid"]] == "ok":
                server.update(c["args"])
        return out
    drain(cloud, transport)
    assert server == {"id": "X", "content": "new", "priority": 4}


def test_things_inside_a_delayed_project_wait_for_it(cloud):
    cloud.enqueue([{"type": "project_add", "temp_id": "p", "args": {"name": "P"}},
                   {"type": "item_add", "temp_id": "i", "args": {"content": "K", "project_id": "p"}}])
    made, busy = set(), [1]

    def transport(tok, form):
        def status(c):
            if c["type"] == "project_add":
                if busy:
                    busy.clear()
                    return {"error": "busy", "http_code": 503}
                made.add("p")
            return "ok" if "p" in made else {"error": "Invalid temporary id", "http_code": 400}
        return reply(form, status)
    drain(cloud, transport)
    assert cloud.pending() == [] and cloud.recent_errors() == []


def test_long_names_are_never_cut(client):
    words = " ".join(f"word{i}" for i in range(400))
    r = client.post("/quick", json={"text": f"tomorrow {words}"}).json()
    task = r["state"]["items"][0]
    assert len(words) > 2000 and task["content"] == words and task["due"]
    assert client.post("/parse", json={"text": words + "x", "original": words}).json()["content"] == words + "x"
    assert client.post("/parse", json={"text": "y" * 5000}).json()["content"] == "y" * 5000


def test_from_is_only_part_of_a_rule_before_a_date():
    p = parse_quick_add("Work every friday from home", [], [], today=TUE)
    assert (p["content"], p["due_string"]) == ("Work from home", "every friday")
    p = parse_quick_add("Work every friday from jan 5", [], [], today=TUE)
    assert (p["content"], p["due_string"]) == ("Work", "every friday from jan 5")


# ----------------------------------------------------------------- found with a real account

def _server(state, seen):
    """A Todoist that, like the real one, sends only the changed project or section, never the tasks inside it."""
    def transport(tok, form):
        full = form["sync_token"] == "*"
        seen.append(full)
        out = {"sync_token": f"k{len(seen)}", "full_sync": full, **(state["all"] if full else state["change"])}
        if not full:
            state["change"] = {}
        return out
    return transport


@pytest.mark.parametrize("kind, flag", [("sections", "is_archived"), ("sections", "is_deleted"),
                                        ("projects", "is_archived"), ("projects", "is_deleted")])
def test_tasks_leave_with_a_place_archived_elsewhere(cloud, kind, flag):
    p, sec = {"id": "P", "name": "P"}, {"id": "S", "name": "S", "project_id": "P"}
    task = {"id": "T", "content": "t", "project_id": "P", "section_id": "S"}
    note = {"id": "N", "item_id": "T", "content": "n"}
    before = {"projects": [p], "sections": [sec], "items": [task], "notes": [note]}
    state, seen = {"all": before, "change": {}}, []
    server = _server(state, seen)
    cloud.sync("tok", transport=server)
    assert len(cloud.view_state()["items"]) == 1
    state["all"] = {"projects": [p] if kind == "sections" else [], "sections": [], "items": [], "notes": []}
    state["change"] = {kind: [{**(sec if kind == "sections" else p), flag: True}]}
    cloud.sync("tok", transport=server)
    st = cloud.view_state()
    assert st["items"] == [] and st["sections"] == [] and st["notes"] == [] and seen == [True, False, True]
    # Restored: its tasks come back too.
    state["all"], state["change"] = before, {kind: [sec if kind == "sections" else p]}
    cloud.sync("tok", transport=server)
    assert [i["id"] for i in cloud.view_state()["items"]] == ["T"] and seen[3:] == [False, True]
    cloud.sync("tok", transport=server)
    assert seen[5:] == [False]


def test_a_project_made_here_needs_no_full_sync(cloud):
    cloud.set_meta("sync_token", "k")
    cloud.set_meta("resource_types", S.RESOURCE_TYPES)
    cloud.enqueue([{"type": "project_add", "temp_id": "tmp", "args": {"name": "P"}}])
    calls = []

    def transport(tok, form):
        calls.append(form["sync_token"])
        return {**reply(form, lambda c: "ok"), "temp_id_mapping": {"tmp": "P1"}, "projects": [{"id": "P1", "name": "P"}]}
    cloud.sync("tok", transport=transport)
    assert calls == ["k"] and [p["id"] for p in cloud.view_state()["projects"]] == ["P1"]


def test_an_update_takes_effect_without_a_restart(tmp_path):
    """Hermes reloads modules named hermes_dashboard_plugin_<name>* from dashboard/, and nothing else."""
    import importlib.util
    import shutil
    dash = tmp_path / "plugin" / "dashboard"
    shutil.copytree(ROOT / "dashboard", dash, ignore=shutil.ignore_patterns("__pycache__"))
    own = "hermes_dashboard_plugin_omnia-tasks"

    def mount():
        for name in [n for n in sys.modules if n == own or n.startswith(own + "_")]:
            assert Path(sys.modules[name].__file__).resolve().is_relative_to(dash.resolve())
            del sys.modules[name]
        spec = importlib.util.spec_from_file_location(own, dash / "plugin_api.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[own] = mod
        spec.loader.exec_module(mod)
        return sys.modules[own + "_backend.store"]
    try:
        first = mount()
        assert not hasattr(first, "UPDATED") and first is not S
        with (dash / "omnia_tasks" / "store.py").open("a") as f:
            f.write("\nUPDATED = True\n")
        assert mount().UPDATED
    finally:
        for name in [n for n in sys.modules if n.startswith(own)]:
            del sys.modules[name]
