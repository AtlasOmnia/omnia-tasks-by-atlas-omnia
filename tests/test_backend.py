import sys
from datetime import date, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

from omnia_tasks.filters import FilterContext, FilterError, evaluate  # noqa: E402
from omnia_tasks.nlp import parse_quick_add, resolve_date  # noqa: E402
from omnia_tasks.store import NetworkError, Store  # noqa: E402

TODAY = date(2026, 10, 18)  # a Sunday

PROJECTS = [
    {"id": "inbox", "name": "Inbox", "parent_id": None},
    {"id": "work", "name": "WORK", "parent_id": None},
    {"id": "work-ops", "name": "Operations", "parent_id": "work"},
    {"id": "design", "name": "Design Team", "parent_id": None},
    {"id": "house", "name": "house repair", "parent_id": None},
    {"id": "lv2", "name": "Launch V2", "parent_id": None},
    {"id": "lv2-iu", "name": "Important - Urgent", "parent_id": "lv2"},
]
SECTIONS = [{"id": "s1", "name": "Read ME", "project_id": "inbox"}]
LABELS = [{"id": "l1", "name": "Web-Shop"}, {"id": "l2", "name": "legal"}, {"id": "l3", "name": "waiting"}]


def item(i, **kw):
    base = {"id": i, "content": f"Task {i}", "project_id": "inbox", "priority": 1, "labels": [],
            "due": None, "checked": False, "parent_id": None, "section_id": None}
    base.update(kw)
    return base


def due(d):
    return {"date": d, "is_recurring": False, "string": d}


# ----------------------------------------------------------------- nlp

@pytest.mark.parametrize("phrase,expected", [
    ("today", "2026-10-18"), ("tomorrow", "2026-10-19"), ("tmr", "2026-10-19"),
    ("monday", "2026-10-19"), ("next monday", "2026-10-19"), ("fri", "2026-10-23"),
    ("next week", "2026-10-19"), ("in 3 days", "2026-10-21"), ("in 2 weeks", "2026-11-01"),
    ("oct 20", "2026-10-20"), ("Oct 1", "2027-10-01"), ("20 oct", "2026-10-20"),
    ("10/25", "2026-10-25"), ("2026-12-01", "2026-12-01"), ("end of month", "2026-10-31"),
    ("next month", "2026-11-01"),
])
def test_resolve_date(phrase, expected):
    assert resolve_date(phrase, TODAY)["date"] == expected


def test_resolve_time_and_recurring():
    r = resolve_date("tomorrow at 5pm", TODAY)
    assert r["datetime"] == "2026-10-19T17:00:00"
    r = resolve_date("every monday", TODAY)
    assert r["is_recurring"] and r["date"] == "2026-10-19"
    assert resolve_date("every day", TODAY)["date"] == "2026-10-18"
    assert resolve_date("gibberish", TODAY) is None


def test_quick_add_full_syntax():
    p = parse_quick_add("Call vendor about paint #Design Team @Web-Shop p1 tomorrow at 3pm",
                        PROJECTS, LABELS, SECTIONS, today=TODAY)
    assert p["content"] == "Call vendor about paint"
    assert p["project_id"] == "design"
    assert p["labels"] == ["Web-Shop"]
    assert p["priority"] == 4
    assert p["due_string"] == "tomorrow at 3pm"
    assert p["due"]["datetime"] == "2026-10-19T15:00:00"
    assert [s["kind"] for s in p["spans"]] == ["project", "label", "priority", "date"]


def test_quick_add_section_and_new_label_and_no_false_dates():
    p = parse_quick_add("Read the manual #Inbox /Read ME @newlabel", PROJECTS, LABELS, SECTIONS, today=TODAY)
    assert p["section_id"] == "s1" and p["labels"] == ["newlabel"] and p["due"] is None
    assert p["content"] == "Read the manual"
    p = parse_quick_add("Buy 3 paint and sunscreen", PROJECTS, LABELS, today=TODAY)
    assert p["due"] is None and p["content"] == "Buy 3 paint and sunscreen"


# ----------------------------------------------------------------- filters

ITEMS = [
    item("a", project_id="work", due=due("2026-10-18")),
    item("b", project_id="work-ops", due=due("2026-10-10"), priority=4),
    item("c", project_id="design", due=due("2026-10-20"), labels=["legal"]),
    item("d", project_id="house", labels=["waiting"], due=due("2026-10-18")),
    item("e", project_id="lv2-iu", due=due("2026-10-18"), labels=["Web-Shop"]),
    item("f", project_id="inbox"),
    item("g", project_id="work", due=due("2026-10-18"), checked=True),
    item("h", project_id="inbox", due={"date": "2026-10-18T08:00:00", "string": "today 8am"}, priority=3),
]


def run(q):
    ctx = FilterContext(PROJECTS, SECTIONS, today=TODAY, now=datetime(2026, 10, 18, 12, 0))
    res = evaluate(q, ITEMS, ctx)
    return [g["item_ids"] for g in res["groups"]], res["warnings"]


def test_real_saved_filters():
    assert run("(TODAY | Overdue ) & ##WORK")[0] == [["a", "b"]]
    assert run("Priority 1")[0] == [["b"]]
    assert run("(next 3 days) & @legal")[0] == [["c"]]
    assert run("(today | overdue) &  !@waiting  & !#Design Team")[0] == [["a", "b", "e", "h"]]
    assert run("#Launch V2/Important - Urgent")[0] == [["e"]]
    assert run("#house | #house repair")[0] == [["d"]]
    assert run("(overdue | today) & @Web-Shop")[0] == [["e"]]
    assert run("no date")[0] == [["f"]]
    assert run("view all")[0] == [["a", "b", "c", "d", "e", "f", "h"]]
    assert run("today, overdue")[0] == [["a", "d", "e", "h"], ["b", "h"]]
    assert run("p2 | search: task f")[0] == [["f", "h"]]


def test_unknown_terms_warn_not_crash():
    ids, warnings = run("#Nope | @legal")
    assert ids == [["c"]] and warnings == ["No project: #Nope"]
    with pytest.raises(FilterError):
        run("(today")


# ----------------------------------------------------------------- store / sync

class FakeTodoist:
    """Minimal stand-in for /api/v1/sync: assigns real ids, can reject or go offline."""

    def __init__(self):
        self.items = {"srv1": item("srv1", content="Existing")}
        self.calls = []
        self.offline = False
        self.reject = set()
        self.n = 0

    def __call__(self, token, form):
        import json
        if self.offline:
            raise NetworkError("offline")
        self.calls.append(form)
        cmds = json.loads(form.get("commands") or "[]")
        status, mapping, changed = {}, {}, []
        for c in cmds:
            a = {k: mapping.get(v, v) if isinstance(v, str) else v for k, v in c["args"].items()}
            if c["type"] in self.reject:
                status[c["uuid"]] = {"error": "Invalid argument", "error_code": 20}
                continue
            if c["type"] == "item_add":
                self.n += 1
                rid = f"real{self.n}"
                mapping[c["temp_id"]] = rid
                self.items[rid] = item(rid, content=a["content"], project_id=a.get("project_id", "inbox"),
                                       parent_id=a.get("parent_id"))
                changed.append(self.items[rid])
            elif c["type"] == "item_close":
                self.items[a["id"]]["checked"] = True
                changed.append(self.items[a["id"]])
            status[c["uuid"]] = "ok"
        full = form["sync_token"] == "*"
        return {"sync_token": f"tok{len(self.calls)}", "full_sync": full, "sync_status": status,
                "temp_id_mapping": mapping, "items": list(self.items.values()) if full else changed,
                "projects": PROJECTS if full else [],
                "user": {"inbox_project_id": "inbox", "start_day": 1, "token": "SECRET"}}


def test_sync_roundtrip_temp_ids_and_no_token_persisted(tmp_path):
    store, srv = Store(tmp_path / "c.sqlite"), FakeTodoist()
    store.sync("t", transport=srv)
    assert "SECRET" not in (tmp_path / "c.sqlite").read_bytes().decode("latin1")
    assert store.view_state()["user"]["inbox_project_id"] == "inbox"
    q = store.enqueue([{"type": "item_add", "temp_id": "tmpA", "args": {"content": "Parent"}}])
    store.enqueue([{"type": "item_add", "args": {"content": "Child", "parent_id": "tmpA"}}])
    view = store.view_state()
    assert {i["content"] for i in view["items"]} == {"Existing", "Parent", "Child"}
    assert view["sync"]["pending"] == 2
    store.sync("t", transport=srv)
    view = store.view_state()
    assert view["sync"]["pending"] == 0
    by = {i["content"]: i for i in view["items"]}
    assert by["Parent"]["id"] == "real1" and by["Child"]["parent_id"] == "real1"
    assert view["sync"]["temp_id_mapping"]["tmpA"] == "real1" and q[0]["temp_id"] == "tmpA"


def test_offline_queue_then_flush(tmp_path):
    store, srv = Store(tmp_path / "c.sqlite"), FakeTodoist()
    store.sync("t", transport=srv)
    srv.offline = True
    store.enqueue([{"type": "item_close", "args": {"id": "srv1"}}])
    with pytest.raises(NetworkError):
        store.sync("t", transport=srv)
    view = store.view_state()
    assert view["sync"]["online"] is False and view["sync"]["pending"] == 1
    assert next(i for i in view["items"] if i["id"] == "srv1")["checked"] is True  # optimistic
    srv.offline = False
    store.sync("t", transport=srv)
    assert store.view_state()["sync"]["pending"] == 0 and srv.items["srv1"]["checked"]


def test_rejected_command_reverts_via_full_sync(tmp_path):
    store, srv = Store(tmp_path / "c.sqlite"), FakeTodoist()
    store.sync("t", transport=srv)
    srv.reject.add("item_close")
    store.enqueue([{"type": "item_close", "args": {"id": "srv1"}}])
    store.sync("t", transport=srv)
    view = store.view_state()
    assert next(i for i in view["items"] if i["id"] == "srv1")["checked"] is False
    assert view["sync"]["errors"][0]["message"] == "Invalid argument"
    assert srv.calls[-1]["sync_token"] == "*"  # forced full resync


# ----------------------------------------------------------------- round 2: reminders, sections, collaborators, uploads

from omnia_tasks.store import apply_command  # noqa: E402


def _state():
    return {t: {} for t in ["projects", "items", "labels", "filters", "notes", "sections", "reminders",
                            "collaborators", "collaborator_states"]}


def test_replay_reminders_section_reorder_and_assignee():
    st = _state()
    st["items"]["i1"] = item("i1", due={"date": "2026-10-19T15:00:00", "string": "tomorrow 3pm"})
    st["sections"]["s1"] = {"id": "s1", "project_id": "inbox", "section_order": 1}
    st["sections"]["s2"] = {"id": "s2", "project_id": "inbox", "section_order": 2}
    apply_command(st, {"type": "reminder_add", "temp_id": "r1", "args": {"item_id": "i1", "type": "relative", "minute_offset": 30}})
    apply_command(st, {"type": "reminder_add", "temp_id": "r2", "args": {"item_id": "i1", "type": "absolute", "due": {"string": "2026-10-19"}}})
    assert st["reminders"]["r1"]["minute_offset"] == 30 and st["reminders"]["r2"]["due"]["date"] == "2026-10-19"
    apply_command(st, {"type": "reminder_delete", "args": {"id": "r1"}})
    assert list(st["reminders"]) == ["r2"]
    apply_command(st, {"type": "section_reorder", "args": {"sections": [{"id": "s2", "section_order": 1}, {"id": "s1", "section_order": 2}]}})
    assert st["sections"]["s2"]["section_order"] == 1
    apply_command(st, {"type": "item_update", "args": {"id": "i1", "responsible_uid": "42"}})
    assert st["items"]["i1"]["responsible_uid"] == "42"
    apply_command(st, {"type": "item_update", "args": {"id": "i1", "due": {"date": "2026-10-21T15:00:00", "string": "every mon 3pm", "is_recurring": True}}})
    assert st["items"]["i1"]["due"]["date"] == "2026-10-21T15:00:00" and st["items"]["i1"]["due"]["is_recurring"]


def test_collaborator_states_keyed_and_resource_change_forces_full(tmp_path):
    store = Store(tmp_path / "c.sqlite")
    calls = []

    def srv(token, form):
        calls.append(form["sync_token"])
        return {"sync_token": "t1", "full_sync": form["sync_token"] == "*", "sync_status": {},
                "collaborators": [{"id": "42", "full_name": "Ana Ruiz", "email": "ana@example.com"}],
                "collaborator_states": [{"project_id": "p1", "user_id": "42", "state": "active"},
                                        {"project_id": "p1", "user_id": "43", "state": "deleted"}]}
    store.set_meta("sync_token", "old-token")  # cache from before the new resource types existed
    store.sync("t", transport=srv)
    assert calls == ["*"]
    v = store.view_state()
    assert [c["id"] for c in v["collaborator_states"]] == ["p1:42"]
    assert v["collaborators"][0]["full_name"] == "Ana Ruiz"
    store.sync("t", transport=srv)
    assert calls == ["*", "t1"]  # incremental afterwards


def test_upload_endpoint_validates_before_network(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from omnia_tasks import api, local, store
    monkeypatch.setattr(api, "_token_or_none", lambda: None)  # never reach the real account from tests
    local.write_settings(tmp_path, {"mode": "todoist"})
    store._STORES.clear()
    app = FastAPI(); app.include_router(api.router)
    c = TestClient(app)
    assert c.post("/upload", json={"file_name": "a.txt", "data_base64": "%%%"}).status_code == 400
    assert c.post("/upload", json={"file_name": "a.txt", "data_base64": ""}).status_code == 422
    assert c.post("/upload", json={"file_name": "a.txt", "data_base64": "aGk="}).status_code == 412  # no token
    assert c.post("/commands", json={"commands": [{"type": "reminder_add", "args": {"item_id": "x", "type": "relative", "minute_offset": 0}}]}).status_code == 200
