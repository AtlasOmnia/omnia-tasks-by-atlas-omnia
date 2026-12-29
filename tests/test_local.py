import base64
import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

from omnia_tasks import local as L  # noqa: E402
from omnia_tasks.store import Store  # noqa: E402

SUN = date(2026, 10, 18)  # Sunday


@pytest.mark.parametrize("due,expected", [
    ({"date": "2026-10-18", "string": "every day"}, "2026-10-19"),
    ({"date": "2026-10-18T09:00:00", "string": "every day at 9am"}, "2026-10-19T09:00:00"),
    ({"date": "2026-10-18", "string": "every 2 weeks"}, "2026-11-01"),
    ({"date": "2026-10-18", "string": "every other week"}, "2026-11-01"),
    ({"date": "2026-10-19", "string": "every mon, fri"}, "2026-10-23"),
    ({"date": "2026-10-15", "string": "every 15th"}, "2026-11-15"),
    ({"date": "2026-10-31", "string": "every month"}, "2026-11-30"),
    ({"date": "2026-01-05", "string": "every jan 5"}, "2027-01-05"),
    ({"date": "2026-10-16", "string": "every weekday"}, "2026-10-19"),
    ({"date": "2026-10-10", "string": "every day"}, "2026-10-19"),   # overdue: never lands in the past
    ({"date": "2026-10-01", "string": "every! 3 days"}, "2026-10-21"),  # from completion date
    ({"date": "2026-10-18", "string": "every last day"}, "2026-10-31"),
])
def test_next_due(due, expected):
    assert L.next_due(due, today=SUN)["date"] == expected


def test_unsupported_rule_is_reported():
    with pytest.raises(L.RecurrenceError):
        L.next_due({"date": "2026-10-18", "string": "every 3rd tuesday"}, today=SUN)
    assert "can't repeat" in L.check_due_arg({"string": "every 3rd tuesday"})
    assert L.check_due_arg({"string": "blorp"}).startswith("Couldn't understand")
    assert L.check_due_arg({"string": "every mon"}) is None and L.check_due_arg({"string": "tomorrow 3pm"}) is None


def test_initial_due_first_occurrence():
    assert L.initial_due({"string": "every monday"}, SUN)["date"] == "2026-10-19"
    assert L.initial_due({"string": "every weekday"}, SUN)["date"] == "2026-10-19"
    assert L.initial_due({"string": "every 15th"}, SUN)["date"] == "2026-11-15"
    assert L.initial_due({"string": "every day 9am"}, SUN)["date"] == "2026-10-18T09:00:00"
    assert L.initial_due({"string": "tomorrow at 3pm"}, SUN)["date"] == "2026-10-19T15:00:00"


def test_resolve_mode(tmp_path):
    assert L.resolve_mode(tmp_path) == "local"
    L.write_settings(tmp_path, {"mode": "todoist"})
    assert L.resolve_mode(tmp_path) == "todoist"
    L.write_settings(tmp_path, {"mode": "nonsense"})
    assert L.resolve_mode(tmp_path) == "local"


# ----------------------------------------------------------------- local store

def local_store(tmp_path):
    return Store(tmp_path / "local.sqlite", "local")


def items(store):
    return {i["content"]: i for i in store.view_state()["items"]}


def test_local_bootstrap_and_no_network(tmp_path):
    s = local_store(tmp_path)
    v = s.view_state()
    assert [p["name"] for p in v["projects"]] == ["Inbox"] and v["user"]["inbox_project_id"] == L.LOCAL_INBOX_ID
    assert v["sync"]["mode"] == "local" and v["sync"]["pending"] == 0 and v["sync"]["has_synced"]

    def boom(*a, **k):
        raise AssertionError("local mode must not call Todoist")
    assert s.sync("tok", transport=boom) == {"local": True}


def test_local_writes_recurrence_and_completion_log(tmp_path):
    s = local_store(tmp_path)
    q = s.enqueue([
        {"type": "item_add", "temp_id": "p", "args": {"content": "Weekly report", "due": {"string": "every monday 9am"}, "labels": ["work"]}},
        {"type": "item_add", "temp_id": "c", "args": {"content": "Gather numbers", "parent_id": "p"}},
        {"type": "item_add", "temp_id": "o", "args": {"content": "One-off", "due": {"string": "tomorrow"}}},
    ])
    assert [x["temp_id"] for x in q] == ["p", "c", "o"] and s.pending() == []
    it = items(s)
    assert it["Weekly report"]["due"]["is_recurring"] and it["Weekly report"]["due"]["date"].endswith("T09:00:00")
    assert "_estimate" not in it["Weekly report"]["due"] and "_pending" not in it["Weekly report"]
    assert [l["name"] for l in s.view_state()["labels"]] == ["work"]  # personal label auto-created
    first = it["Weekly report"]["due"]["date"]
    s.enqueue([{"type": "item_close", "args": {"id": "c"}}, {"type": "item_close", "args": {"id": "p"}}])
    it = items(s)
    assert it["Weekly report"]["checked"] is False and it["Weekly report"]["due"]["date"] > first
    assert it["Gather numbers"]["checked"] is False  # sub-tasks reopen on recurrence
    s.enqueue([{"type": "item_close", "args": {"id": "o"}}])
    assert items(s)["One-off"]["checked"] is True
    done = s.completed_local(7)
    assert sorted(d["content"] for d in done) == ["Gather numbers", "One-off", "Weekly report"]
    s.enqueue([{"type": "item_uncomplete", "args": {"id": "o"}}])
    assert sorted(d["content"] for d in s.completed_local(7)) == ["Gather numbers", "Weekly report"]
    assert items(s)["One-off"]["checked"] is False


def test_local_batch_is_atomic(tmp_path):
    s = local_store(tmp_path)
    with pytest.raises(ValueError, match="Couldn't understand"):
        s.enqueue([{"type": "item_add", "args": {"content": "ok"}},
                   {"type": "item_add", "args": {"content": "bad", "due": {"string": "blorp"}}}])
    assert items(s) == {}
    with pytest.raises(ValueError, match="Inbox"):
        s.enqueue([{"type": "project_delete", "args": {"id": L.LOCAL_INBOX_ID}}])
    with pytest.raises(ValueError, match="not found"):
        s.enqueue([{"type": "item_close", "args": {"id": "nope"}}])


def test_local_survives_restart(tmp_path):
    s = local_store(tmp_path)
    s.enqueue([{"type": "project_add", "temp_id": "pp", "args": {"name": "Garden"}},
               {"type": "item_add", "args": {"content": "Order seeds", "project_id": "pp"}}])
    s2 = local_store(tmp_path)
    v = s2.view_state()
    assert {p["name"] for p in v["projects"]} == {"Inbox", "Garden"}
    assert [i["project_id"] for i in v["items"]] == ["pp"]


# ----------------------------------------------------------------- API in local mode

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from omnia_tasks import api, store
    monkeypatch.setattr(api, "_token_or_none", lambda: None)
    monkeypatch.setattr(store, "resolve_token", lambda: None)
    store._STORES.clear()
    app = FastAPI(); app.include_router(api.router)
    return TestClient(app)


def test_api_fresh_install_is_local(client, tmp_path):
    st = client.get("/state").json()
    assert st["mode"] == "local" and st["configured"] is True and st["projects"][0]["name"] == "Inbox"
    assert client.post("/settings", json={"mode": "todoist"}).status_code == 412  # no API key
    r = client.post("/quick", json={"text": "Call vendor tomorrow 3pm p1 @supplies"}).json()
    assert r["state"]["sync"]["pending"] == 0
    t = next(i for i in r["state"]["items"] if i["content"] == "Call vendor")
    assert t["due"]["date"].endswith("T15:00:00") and t["priority"] == 4 and t["labels"] == ["supplies"]
    assert client.post("/commands", json={"commands": [{"type": "item_add", "args": {"content": "x", "due": {"string": "blorp"}}}]}).status_code == 422
    client.post("/commands", json={"commands": [{"type": "item_close", "args": {"id": t["id"]}}]})
    assert [i["content"] for i in client.get("/completed?days=7").json()["items"]] == ["Call vendor"]
    assert client.post("/sync", json={}).json()["local"] is True


def test_api_local_attachments(client):
    up = client.post("/upload", json={"file_name": "../../etc/pw d.txt", "file_type": "text/plain",
                                      "data_base64": base64.b64encode(b"hello").decode()}).json()["file_attachment"]
    assert up["file_url"].startswith("local:") and "/" not in up["file_name"]
    got = client.get(f"/files/{up['local_file_id']}").json()
    assert base64.b64decode(got["data_base64"]) == b"hello"
    assert client.get("/files/..%2F..").status_code == 404
    assert client.get("/files/zzzz").status_code == 404


def test_api_import_from_todoist_cache(client, tmp_path):
    assert client.post("/import-from-todoist", json={"confirm": True}).status_code == 412
    # Build a fake synced Todoist cache in this home.
    t = Store(L.data_dir(tmp_path) / "cache.sqlite", "todoist")
    t.set_meta("sync_token", "tok")
    t.set_meta("user", {"inbox_project_id": "in1", "full_name": "Sam", "start_day": 7, "token": "SECRET"})
    with t._conn() as c:
        for typ, row in [("projects", {"id": "in1", "name": "Inbox", "inbox_project": True}),
                         ("items", {"id": "a", "content": "Real task", "project_id": "in1", "responsible_uid": "9"}),
                         ("items", {"id": "b", "content": "Done task", "project_id": "in1", "checked": True})]:
            c.execute("INSERT INTO resources(type, id, data) VALUES(?,?,?)", (typ, row["id"], json.dumps(row)))
    from omnia_tasks import store
    store._STORES.clear()
    assert client.post("/import-from-todoist", json={}).status_code == 422  # needs explicit confirm
    r = client.post("/import-from-todoist", json={"confirm": True}).json()
    assert r["copied"]["items"] == 1 and r["mode"] == "local"
    client.post("/settings", json={"mode": "local"})  # local switch never needs a key
    st = client.get("/state").json()
    assert st["mode"] == "local" and [i["content"] for i in st["items"]] == ["Real task"]
    assert "responsible_uid" not in st["items"][0] and st["user"]["full_name"] == "Sam"
    assert "SECRET" not in (L.data_dir(tmp_path) / "local.sqlite").read_bytes().decode("latin1")
