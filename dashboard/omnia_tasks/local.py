"""Local-only mode: settings, recurrence, and local application of commands.

In local mode the plugin never contacts Todoist. Commands are applied straight to the
local database (no queue), recurring tasks advance locally, completions are logged so
the Completed view works offline, and attachments are stored as files on disk.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .nlp import MONTHS, WEEKDAYS, _parse_time, add_months, resolve_date, split_bounds

MODES = ("local", "todoist")
LOCAL_INBOX_ID = "local-inbox"


# --------------------------------------------------------------------------- settings

def data_dir(home: Path) -> Path:
    return home / "plugin-data" / "omnia-tasks"


def private_dir(path: Path) -> Path:
    """Create ``path`` readable by its owner only (tasks are personal). Windows keeps the profile ACL."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        path.chmod(0o700)
    return path


def touch_private(path: Path) -> None:
    """Create a missing file owner-only, whatever the process umask is."""
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        pass


def read_settings(home: Path) -> dict[str, Any]:
    try:
        data = json.loads((data_dir(home) / "settings.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_settings(home: Path, settings: dict[str, Any]) -> None:
    d = private_dir(data_dir(home))
    tmp = d / f"settings.json.{uuid.uuid4().hex}.tmp"
    touch_private(tmp)
    tmp.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    tmp.replace(d / "settings.json")


def resolve_mode(home: Path) -> str:
    """Local until the user chooses Todoist sync. A key being present is not a choice."""
    mode = read_settings(home).get("mode")
    return mode if mode in MODES else "local"


# --------------------------------------------------------------------------- recurrence

class RecurrenceError(ValueError):
    pass


_WD = "|".join(sorted(WEEKDAYS, key=len, reverse=True))
_MO = "|".join(sorted(MONTHS, key=len, reverse=True))
_TIME_TAIL = re.compile(r"\s+(?:(at)\s*)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", re.I)
_FOR_TAIL = re.compile(r"\s+for\s+\d+\b", re.I)


def _split_time(body: str) -> tuple[str, str]:
    """("every day", "T09:00:00") from "every day at 9". A number alone ("every 3") is not a time."""
    m = _TIME_TAIL.search(body)
    if not m or not (m.group(1) or m.group(3) or m.group(4)):
        return body.strip(), ""
    t = _parse_time(m.group(2), m.group(3), m.group(4), m.group(1))
    if t is None:
        raise RecurrenceError(f"{m.group(0).strip()!r} is not a time.")
    return body[:m.start()].strip(), f"T{t[0]:02d}:{t[1]:02d}:00"


def _rule(string: str) -> tuple[str, Any, bool]:
    """Parse a Todoist-style recurrence into (kind, arg, from_completion)."""
    s = re.sub(r"\s+", " ", split_bounds(string)[0].lower())
    if _FOR_TAIL.search(s):
        raise RecurrenceError("Local mode can't use 'for …' on a repeating date. Use 'until <date>' instead.")
    m = re.match(r"^(every!|every|ev!|ev)\s+(.*)$", s)
    if not m:
        raise RecurrenceError(f"Not a recurring date: {string!r}")
    from_completion = m.group(1).endswith("!")
    body = _split_time(m.group(2))[0]
    body = re.sub(r"^other\s+", "2 ", body)
    if body in ("day", "morning", "evening", "night", "afternoon"):
        return "days", 1, from_completion
    if body in ("weekday", "workday", "work day"):
        return "weekday", None, from_completion
    if body in ("weekend",):
        return "weekdays", [5, 6], from_completion
    if body == "week":
        return "weeks", 1, from_completion
    if body == "month":
        return "months", 1, from_completion
    if body == "year":
        return "years", 1, from_completion
    m2 = re.fullmatch(r"(\d+) (day|days|week|weeks|month|months|year|years)", body)
    if m2:
        unit, n = m2.group(2).rstrip("s") + "s", int(m2.group(1))
        if not 1 <= n <= 1000:
            raise RecurrenceError("Repeat every 1 to 1000 days, weeks, months or years.")
        return unit, n, from_completion
    if re.fullmatch(rf"(?:(?:{_WD})(?:\s*(?:,|and)\s*)?)+", body):
        days = sorted({WEEKDAYS[w] for w in re.findall(_WD, body)})
        return "weekdays", days, from_completion
    m2 = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?(?: of the month)?", body)
    if m2 and 1 <= int(m2.group(1)) <= 31:
        return "monthday", int(m2.group(1)), from_completion
    m2 = re.fullmatch(r"last day(?: of the month)?", body)
    if m2:
        return "monthday", 31, from_completion
    m2 = re.fullmatch(rf"({_MO}) (\d{{1,2}})(?:st|nd|rd|th)?|(\d{{1,2}})(?:st|nd|rd|th)? ({_MO})", body)
    if m2 and 1 <= int(m2.group(2) or m2.group(3)) <= calendar.monthrange(2024, MONTHS[m2.group(1) or m2.group(4)])[1]:
        month = MONTHS[m2.group(1) or m2.group(4)]
        day = int(m2.group(2) or m2.group(3))
        return "yearday", (month, day), from_completion
    raise RecurrenceError(f"Local mode can't repeat {string!r} yet. Try e.g. 'every day', 'every 2 weeks', "
                          "'every mon, fri', 'every 15th', 'every jan 5'.")


def _step(kind: str, arg: Any, d: date, anchor: Optional[int] = None) -> date:
    """The occurrence after ``d``. ``anchor`` is the intended day of the month, so a rule
    that starts on the 31st returns to the 31st after a shorter month."""
    if kind == "days":
        return d + timedelta(days=arg)
    if kind == "weeks":
        return d + timedelta(weeks=arg)
    if kind == "months":
        return add_months(d, arg, anchor)
    if kind == "years":
        return add_months(d, 12 * arg, anchor)
    if kind == "weekday":
        n = d + timedelta(days=1)
        while n.weekday() >= 5:
            n += timedelta(days=1)
        return n
    if kind == "weekdays":
        n = d + timedelta(days=1)
        while n.weekday() not in arg:
            n += timedelta(days=1)
        return n
    if kind == "monthday":
        this = date(d.year, d.month, min(arg, calendar.monthrange(d.year, d.month)[1]))
        return this if this > d else add_months(d.replace(day=1), 1, arg)
    if kind == "yearday":
        month, day = arg
        for y in (d.year, d.year + 1, d.year + 2):
            try:
                c = date(y, month, min(day, calendar.monthrange(y, month)[1]))
            except ValueError:
                continue
            if c > d:
                return c
    raise RecurrenceError("Could not compute the next date")


def _bound(phrase: Optional[str], today: date, start_day: int) -> Optional[dict[str, Any]]:
    if not phrase:
        return None
    r = resolve_date(phrase, today, start_day)
    if not r or not r.get("date") or r["is_recurring"]:
        raise RecurrenceError(f"Couldn't understand the date {phrase!r}.")
    return r


def _zone(name: Any) -> Optional[tzinfo]:
    """The task's own time zone, or None for this computer's (unknown name, or no zone data on Windows)."""
    try:
        return ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        return None


def next_due(due: dict[str, Any], today: Optional[date] = None) -> Optional[dict[str, Any]]:
    """The due object after completing one occurrence, or ``None`` when the series has ended.

    Keeps the time and the rule. ``every`` advances from the due date and always lands after
    today, like Todoist; ``every!`` advances from the completion date."""
    fixed_zone = str(due.get("date") or "").endswith("Z")  # Todoist tasks pinned to a time zone: step the local day, not the UTC one
    zone = _zone(due.get("timezone")) if fixed_zone else None
    today = today or datetime.now(zone).date()
    raw = due.get("date") or today.isoformat()
    if fixed_zone:
        raw = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(zone).replace(tzinfo=None).isoformat()
    cur = date.fromisoformat(raw[:10])
    time_part = raw[10:] if "T" in raw else ""
    string = due.get("string") or ""
    kind, arg, from_completion = _rule(string)
    anchor = None if from_completion else int(due.get("anchor_day") or cur.day)
    end = due.get("end_date")
    if not end:  # copied from Todoist, which sends only the text
        bound = _bound(split_bounds(string)[2], cur, 1)
        end = bound["date"] if bound else None
    try:
        nxt = _step(kind, arg, today if from_completion else cur, anchor)
        guard = 0
        while nxt <= today:
            nxt = _step(kind, arg, nxt, anchor)
            guard += 1
            if guard > 50000:
                raise RecurrenceError("Recurrence did not advance")
    except (OverflowError, ValueError) as exc:
        raise exc if isinstance(exc, RecurrenceError) else RecurrenceError("Could not compute the next date") from None
    if end and nxt.isoformat() > end:
        return None
    out = {**{k: v for k, v in due.items() if not k.startswith("_")}, "date": nxt.isoformat() + time_part,
           "is_recurring": True}
    if fixed_zone:
        out["date"] = datetime.fromisoformat(out["date"]).replace(tzinfo=zone).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if anchor and kind in ("months", "years"):
        out["anchor_day"] = anchor
    if end:
        out["end_date"] = end
    return out


# --------------------------------------------------------------------------- validation

def is_recurring_phrase(string: str) -> bool:
    return string.strip().lower().startswith(("every", "ev ", "ev!"))


def check_due_arg(due: Any, start_day: int = 1, today: Optional[date] = None,
                  known_rule: Optional[str] = None) -> Optional[str]:
    """Return an error message when local mode cannot interpret a due argument. A task that already has
    ``known_rule`` (copied from Todoist) may still be moved to another day."""
    if due is None:
        return None
    if not isinstance(due, dict):
        return "A due date must be an object."
    string = str(due.get("string") or "").strip()
    if due.get("date"):
        try:
            datetime.fromisoformat(str(due["date"]).replace("Z", "+00:00"))
            if due.get("is_recurring") and string != known_rule:
                _rule(string)
        except RecurrenceError as exc:
            return str(exc)
        except ValueError:
            return f"Couldn't understand the date {due['date']!r}."
        return None
    if not string:
        return None
    if is_recurring_phrase(string):
        try:
            initial_due(due, today, start_day)
        except RecurrenceError as exc:
            return str(exc)
        return None
    return None if resolve_date(string, today, start_day) else f"Couldn't understand the date {string!r}."


def initial_due(due: dict[str, Any], today: Optional[date] = None, start_day: int = 1) -> Optional[dict[str, Any]]:
    """Resolve a fresh due string the way the server would (first occurrence for rules)."""
    string = str(due.get("string") or "").strip()
    if due.get("date") or not string:
        return None
    today = today or date.today()
    if not is_recurring_phrase(string):
        r = resolve_date(string, today, start_day)
        if not r:
            return None
        if r.get("date") is None:
            return {}
        return {"date": r.get("datetime") or r["date"], "string": string, "is_recurring": False, "lang": "en",
                "timezone": None}
    kind, arg, _ = _rule(string)
    core, start_text, end_text = split_bounds(string)
    start = _bound(start_text, today, start_day)
    base = max(today, date.fromisoformat(start["date"])) if start else today
    end = _bound(end_text, base, start_day)  # "starting jan 5 until dec 30" ends the December after January 5
    first = base if _matches(kind, arg, base) else _step(kind, arg, base)
    if end and first.isoformat() > end["date"]:
        raise RecurrenceError("That repeating date ends before it starts.")
    timed = _split_time(core)[1] or next((x["datetime"][10:] for x in (end, start) if x and x.get("datetime")), "")
    out = {"date": first.isoformat() + timed, "string": string, "is_recurring": True,
           "lang": "en", "timezone": None}
    if kind in ("months", "years"):
        out["anchor_day"] = first.day
    if end:
        out["end_date"] = end["date"]
    return out


def _matches(kind: str, arg: Any, d: date) -> bool:
    if kind == "weekday":
        return d.weekday() < 5
    if kind == "weekdays":
        return d.weekday() in arg
    if kind == "monthday":
        return d.day == min(arg, calendar.monthrange(d.year, d.month)[1])
    if kind == "yearday":
        return (d.month, d.day) == arg
    return True


def new_id() -> str:
    return uuid.uuid4().hex[:16]
