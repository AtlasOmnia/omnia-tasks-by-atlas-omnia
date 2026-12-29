"""Natural-language parsing for quick add and offline due-date estimates.

The Todoist server is the source of truth for due-date parsing: every write sends
``due: {"string": ...}`` and the server's interpretation replaces the local estimate
on the next sync. The local parser only exists so the UI is correct while offline
and so quick-add can split ``#project @label p1 <date>`` tokens out of the title.
"""
from __future__ import annotations

import calendar
import difflib
import re
from datetime import date, datetime, timedelta
from typing import Any, Optional

WEEKDAYS = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}
MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
    "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_WD = "|".join(sorted(WEEKDAYS, key=len, reverse=True))
_MO = "|".join(sorted(MONTHS, key=len, reverse=True))
_TIME = r"(?:(?P<at>at|@)\s*)?(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm|a|p)?"

# Ordered: longest/most specific first. Each pattern must match a whole phrase.
_DATE_PATTERNS = [
    rf"(?:next|this)\s+(?:{_WD})",
    r"next\s+(?:week|month|year|weekend)",
    r"this\s+weekend",
    r"in\s+\d+\s+(?:days?|weeks?|months?|years?)",
    r"in\s+(?:a|one)\s+(?:day|week|month|year)",
    rf"(?:{_MO})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?",
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MO})(?:\s+\d{{4}})?",
    r"\d{4}-\d{2}-\d{2}",
    r"\d{1,2}/\d{1,2}(?:/\d{2,4})?",
    rf"(?:{_WD})",
    r"today|tod|tonight|tomorrow|tmr|tmrw|tom|yesterday|someday|no date",
    r"(?:end of|eo)\s*(?:month|week)|eom|eow",
    r"\d+\s+days?",
]
_DATE_RE = re.compile(
    r"(?<![\w#@/])(?P<date>(?:" + "|".join(_DATE_PATTERNS) + r"))"
    r"(?P<time>\s+" + _TIME + r")?(?![\w])",
    re.IGNORECASE,
)
# "every day starting jan 5 until mar 1": optional bounds, only meaningful on a repeating date.
_BOUND_WORDS = r"(?:starting|from|until|ending)"
_BOUND_SPLIT_RE = re.compile(
    rf"\s+({_BOUND_WORDS})\s+(.+?)(?=\s+{_BOUND_WORDS}\s|$)", re.IGNORECASE)
_BARE_TIME_RE = re.compile(r"(?<![\w#@/])(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)(?![\w])", re.IGNORECASE)


def add_months(d: date, months: int, day: Optional[int] = None) -> date:
    """``d`` plus ``months``, on ``day`` (default: the same day), clipped to the month's length."""
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(day or d.day, calendar.monthrange(y, m)[1]))


def split_bounds(phrase: str) -> tuple[str, Optional[str], Optional[str]]:
    """Split ``every day starting jan 5 until mar 1`` into (rule, start phrase, end phrase)."""
    start = end = None
    for m in _BOUND_SPLIT_RE.finditer(phrase):
        if m.group(1).lower() in ("starting", "from"):
            start = m.group(2).strip()
        else:
            end = m.group(2).strip()
    return _BOUND_SPLIT_RE.sub("", phrase).strip(), start, end


def _next_weekday(today: date, wd: int, *, force_next: bool = False) -> date:
    delta = (wd - today.weekday()) % 7
    if delta == 0 or force_next:
        delta = delta or 7
    return today + timedelta(days=delta)


def _parse_time(h: Optional[str], m: Optional[str], ap: Optional[str], at: Optional[str] = None) -> Optional[tuple[int, int]]:
    if h is None:
        return None
    hour, minute = int(h), int(m or 0)
    ap = (ap or "").lower()
    if not ap and m is None and not at:
        return None  # a bare number is not a time
    if ap.startswith("p") and hour < 12:
        hour += 12
    if ap.startswith("a") and hour == 12:
        hour = 0
    if hour > 23 or minute > 59 or (ap and not 1 <= int(h) <= 12):
        return None
    return hour, minute


def resolve_date(phrase: str, today: Optional[date] = None, start_day: int = 1) -> Optional[dict[str, Any]]:
    """Resolve a due phrase to ``{date, datetime?, is_recurring}``; ``None`` if unknown.

    ``start_day`` follows Todoist (1=Monday … 7=Sunday) and anchors "next week".
    """
    try:
        return _resolve(phrase, today or date.today(), start_day)
    except (OverflowError, ValueError):  # "in 99999999 days"
        return None


def _resolve(phrase: str, today: date, start_day: int) -> Optional[dict[str, Any]]:
    text = re.sub(r"\s+", " ", phrase.strip().lower())
    if not text:
        return None
    if re.match(r"(?:every|ev)(?:!|\s)", text):
        from . import local  # the one reader of repeating dates; it imports this module
        try:
            due = local.initial_due({"string": text}, today, start_day)
        except local.RecurrenceError:
            return None
        out: dict[str, Any] = {"date": due["date"][:10], "is_recurring": True}
        if "T" in due["date"]:
            out["datetime"] = due["date"]
        return out
    return _resolve_plain(text, today, start_day)


def _resolve_plain(text: str, today: date, start_day: int) -> Optional[dict[str, Any]]:
    if text == "no date":
        return {"date": None, "is_recurring": False}
    time_part = None
    m = re.match(r"^(?P<d>.*?)(?:\s+" + _TIME + r")?$", text)
    if m and m.group("h") is not None:
        time_part = _parse_time(m.group("h"), m.group("m"), m.group("ap"), m.group("at"))
        if time_part is not None:
            text = m.group("d").strip()
    if not text and time_part:
        text = "today"
    d = _resolve_date_only(text, today, start_day)
    if d is None:
        return None
    out: dict[str, Any] = {"date": d.isoformat(), "is_recurring": False}
    if time_part:
        out["datetime"] = datetime(d.year, d.month, d.day, *time_part).isoformat()
    return out


def _resolve_date_only(text: str, today: date, start_day: int) -> Optional[date]:
    if text in ("today", "tod", "tonight"):
        return today
    if text in ("tomorrow", "tmr", "tmrw", "tom"):
        return today + timedelta(days=1)
    if text == "yesterday":
        return today - timedelta(days=1)
    if text in ("someday",):
        return None
    if text in ("end of month", "eom", "eo month"):
        return date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])
    if text in ("end of week", "eow", "eo week"):
        return today + timedelta(days=(4 - today.weekday()) % 7)
    if text == "next week":
        wd = (start_day - 1) % 7
        return _next_weekday(today, wd, force_next=True)
    if text == "next weekend":
        return _next_weekday(today, 5, force_next=True) + (timedelta(days=7) if today.weekday() >= 5 else timedelta())
    if text == "this weekend":
        return today if today.weekday() >= 5 else _next_weekday(today, 5)
    if text == "next month":
        return add_months(today.replace(day=1), 1)
    if text == "next year":
        return date(today.year + 1, 1, 1)
    m = re.fullmatch(r"(?:in\s+)?(\d+|a|one)\s+(days?|weeks?|months?|years?)", text)
    if m:
        n = 1 if m.group(1) in ("a", "one") else int(m.group(1))
        unit = m.group(2)
        if unit.startswith("day"):
            return today + timedelta(days=n)
        if unit.startswith("week"):
            return today + timedelta(weeks=n)
        if unit.startswith("month"):
            return add_months(today, n)
        return add_months(today, 12 * n)
    m = re.fullmatch(rf"(?:(next|this)\s+)?({_WD})", text)
    if m:
        return _next_weekday(today, WEEKDAYS[m.group(2)], force_next=m.group(1) == "next")
    m = re.fullmatch(rf"({_MO})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?", text) or None
    if m:
        return _month_day(today, MONTHS[m.group(1)], int(m.group(2)), m.group(3))
    m = re.fullmatch(rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MO})(?:\s+(\d{{4}}))?", text)
    if m:
        return _month_day(today, MONTHS[m.group(2)], int(m.group(1)), m.group(3))
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", text)
    if m:  # US ordering, matching the account's date_format
        y = m.group(3)
        if y and len(y) == 2:
            y = "20" + y
        return _month_day(today, int(m.group(1)), int(m.group(2)), y)
    return None


def _month_day(today: date, month: int, day: int, year: Optional[str]) -> Optional[date]:
    try:
        if year:
            return date(int(year), month, day)
        d = date(today.year, month, day)
        return d if d >= today else date(today.year + 1, month, day)
    except ValueError:
        return None


# What may follow a repeating date and still belong to it. If the rule reader could not take it in, the
# rule means something we can't keep, so the phrase is left alone instead of being cut short.
_ORDINAL = r"\d+(?:st|nd|rd|th)"
_NTH = rf"(?:first|second|third|fourth|fifth|last|other)\s+(?:{_WD}|{_MO}|days?|weeks?|weekdays?|weekends?|months?|of\b|\d)"
_FROM_DATE = rf"from\s+(?=(?:{_WD}|{_MO}|the|next|this|today|tomorrow|in)\b|\d)"  # not "every friday from home"
_MORE_RULE = re.compile(
    rf"(?:(?:and|or|on|in)\s+)?(?:the\s+)?(?:{_WD}|{_MO}|{_ORDINAL}|{_NTH}|every)\b|for\s+\d+\b|of\s+(?:the|each|every)\b|"
    rf"at\s+\d+|\d{{1,2}}(?::\d{{2}}|\s*[ap]m\b)|(?:starting|until|ending)\b|{_FROM_DATE}", re.IGNORECASE)
# The words a rule we can't keep is made of: a one-off date is never picked out of the middle of them.
_RULE_TOKEN = re.compile(
    rf"[\s,]*(?:(?:starting\s+|{_FROM_DATE}|until\s+|ending\s+)(?:next\s+|this\s+|in\s+\d+\s+)?\S+(?:\s+{_ORDINAL}|\s+\d{{1,4}})?|"
    rf"(?:for|at|on|in|of|and|or)\s+(?=the\b|{_WD}\b|{_MO}\b|\d)|the\b|{_NTH}|(?:{_WD}|{_MO}|{_ORDINAL}|"
    r"days?|weeks?|weekdays?|weekends?|months?|years?|quarters?|hours?|minutes?)(?![\w'\u2019])|\d{1,4}(?::\d{2})?(?:\s*[ap]m)?\b)",
    re.IGNORECASE)


def _repeat_phrase(text: str, start: int, stop: int, today: Optional[date], start_day: int) -> tuple[int, int]:
    """Read the repeating date at ``start``. Returns (end of the phrase, end of the words it covers). The first
    equals ``start`` when there is no rule we can keep; the second then still covers a rule's own words."""
    ends = [start + m.end() for m in re.finditer(r"\S+", text[start:stop])][1:14]
    for end in reversed(ends):
        phrase = text[start:end].rstrip(",.;")
        if re.search(r"\b(?:and|or)$", phrase, re.I) or resolve_date(phrase, today, start_day) is None:
            continue
        end = start + len(phrase)
        rest = text[end:stop].lstrip(" ,")
        if (rest and re.fullmatch(r"\S+\s+\d+", phrase)) or _MORE_RULE.match(rest):
            break  # "every 3 customers" is not "every 3rd"; "every day for 2 weeks" is not "every day"
        return end, end
    first = re.match(r"\S+", text[start:stop])
    end = start + first.end() if first else start
    while (m := _RULE_TOKEN.match(text, end, stop)) and m.end() > end:
        end = m.end()
    return start, end


def _new_words(text: str, original: str) -> list[tuple[int, int]]:
    """Where ``text`` has words that ``original`` does not."""
    words = [(m.start(), m.end()) for m in re.finditer(r"\S+", text)]
    old, new = original.split(), [text[a:b] for a, b in words]
    while old and new and old[0] == new[0]:  # an edit is usually in one place: compare only that part
        del old[0], new[0], words[0]
    while old and new and old[-1] == new[-1]:
        del old[-1], new[-1], words[-1]
    if len(old) * len(new) > 40000:  # a rewrite of a very long name: a full comparison could take seconds
        known = set(old)
        return [w for w, word in zip(words, new) if word not in known]
    diff = difflib.SequenceMatcher(None, old, new, autojunk=False)
    return [w for op, _, _, j1, j2 in diff.get_opcodes() if op != "equal" for w in words[j1:j2]]


PARSE_LIMIT = 2000


def parse_long(text: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """``parse_quick_add`` on the start of a very long name. The rest is kept as it was typed."""
    if len(text) <= PARSE_LIMIT:
        return parse_quick_add(text, *args, **kwargs)
    space = text.rfind(" ", 0, PARSE_LIMIT)
    cut = space if space > 0 else PARSE_LIMIT
    if kwargs.get("original") is not None:
        kwargs["original"] = kwargs["original"][:PARSE_LIMIT + 200]
    out = parse_quick_add(text[:cut], *args, **kwargs)
    out["content"] = (out["content"] + text[cut:]).strip()
    return out


def parse_quick_add(
    text: str,
    projects: list[dict[str, Any]],
    labels: list[dict[str, Any]],
    sections: Optional[list[dict[str, Any]]] = None,
    today: Optional[date] = None,
    start_day: int = 1,
    original: Optional[str] = None,
) -> dict[str, Any]:
    """Split Todoist quick-add syntax into fields, returning highlight spans too.

    Supports ``#Project`` (multi-word names matched greedily against known projects),
    ``/Section``, ``@label``, ``p1``–``p4``, ``!!1``–``!!4`` and a natural-language date.

    When an existing name is edited, pass it as ``original``: only the part that changed is read, so a
    task called "Review friday notes" keeps its name and date.
    """
    new_words = _new_words(text, original) if original is not None else []
    reserved: list[tuple[int, int]] = []

    sections = sections or []
    spans: list[dict[str, Any]] = []
    result: dict[str, Any] = {"project_id": None, "section_id": None, "labels": [], "priority": None,
                              "due_string": None, "due": None}

    def taken(a: int, b: int) -> bool:
        if original is not None:
            if any(not any(x <= a + m.start() and a + m.end() <= y for x, y in new_words)
                   for m in re.finditer(r"\S+", text[a:b])):
                return True
            if re.search(rf"(?<!\w){re.escape(text[a:b].strip())}(?!\w)", original, re.IGNORECASE):
                return True  # it was already part of the name
        if any(a < y and b > x for x, y in reserved):
            return True
        return any(not (b <= s["start"] or a >= s["end"]) for s in spans)

    # Projects: greedy match against known names (longest first), else a single word.
    proj_names = sorted(((p["name"], p) for p in projects if not p.get("is_deleted")), key=lambda x: -len(x[0]))
    for m in re.finditer(r"(?<!\S)#", text):
        rest = text[m.end():]
        hit = next((p for name, p in proj_names if rest.lower().startswith(name.lower())
                    and (len(rest) == len(name) or not rest[len(name)].isalnum())), None)
        if hit:
            end = m.end() + len(hit["name"])
            if not taken(m.start(), end):
                spans.append({"start": m.start(), "end": end, "kind": "project", "value": hit["id"], "label": hit["name"]})
                result["project_id"] = hit["id"]
                break
    pid = result["project_id"]
    if pid:
        sec_names = sorted(((s["name"], s) for s in sections if s.get("project_id") == pid and not s.get("is_deleted")),
                           key=lambda x: -len(x[0]))
        for m in re.finditer(r"(?<!\S)/", text):
            rest = text[m.end():]
            hit = next((s for name, s in sec_names if rest.lower().startswith(name.lower())), None)
            if hit and not taken(m.start(), m.end() + len(hit["name"])):
                spans.append({"start": m.start(), "end": m.end() + len(hit["name"]), "kind": "section",
                              "value": hit["id"], "label": hit["name"]})
                result["section_id"] = hit["id"]
                break

    label_names = sorted((l["name"] for l in labels if not l.get("is_deleted")), key=lambda n: -len(n))
    for m in re.finditer(r"(?<!\S)@", text):
        rest = text[m.end():]
        name = next((n for n in label_names if rest.lower().startswith(n.lower())
                     and (len(rest) == len(n) or not (rest[len(n)].isalnum() or rest[len(n)] in "-_"))), None)
        if name is None:
            wm = re.match(r"[\w\-]+", rest)
            if not wm:
                continue
            name = wm.group(0)
        end = m.end() + len(name)
        if taken(m.start(), end):
            continue
        spans.append({"start": m.start(), "end": end, "kind": "label", "value": name, "label": name})
        if name.lower() not in [x.lower() for x in result["labels"]]:
            result["labels"].append(name)

    for m in re.finditer(r"(?<!\S)(?:p|!!)([1-4])(?!\S)", text, re.IGNORECASE):
        if not taken(m.start(), m.end()):
            spans.append({"start": m.start(), "end": m.end(), "kind": "priority", "value": 5 - int(m.group(1)),
                          "label": f"P{m.group(1)}"})
            result["priority"] = 5 - int(m.group(1))

    for m in re.finditer(r"(?<![\w#@/])(?:every|ev)(?=!|\s)", text, re.IGNORECASE):
        stop = min([x["start"] for x in spans if x["start"] >= m.start()] + [len(text)])
        end, covered = _repeat_phrase(text, m.start(), stop, today, start_day)
        if end > m.start() and not taken(m.start(), end):
            phrase = text[m.start():end]
            spans.append({"start": m.start(), "end": end, "kind": "date", "value": phrase, "label": phrase})
            result["due_string"], result["due"] = phrase, resolve_date(phrase, today, start_day)
            break
        reserved.append((m.start(), covered))
    for m in () if result["due_string"] else _DATE_RE.finditer(text):
        for end in (m.end(), m.end("date")):  # "friday 3 mops": the 3 is not a time
            phrase = text[m.start():end].strip()
            resolved = resolve_date(phrase, today, start_day)
            if resolved is not None:
                break
        if resolved is None or taken(m.start(), end):
            continue
        spans.append({"start": m.start(), "end": end, "kind": "date", "value": phrase, "label": phrase})
        result["due_string"] = phrase
        result["due"] = resolved
        break
    if result["due_string"] is None:
        for m in _BARE_TIME_RE.finditer(text):
            if taken(m.start(), m.end()):
                continue
            phrase = m.group(0).strip()
            resolved = resolve_date(phrase, today, start_day)
            if resolved:
                spans.append({"start": m.start(), "end": m.end(), "kind": "date", "value": phrase, "label": phrase})
                result["due_string"], result["due"] = phrase, resolved
                break

    spans.sort(key=lambda s: s["start"])
    content, cursor = [], 0
    for s in spans:
        content.append(text[cursor:s["start"]])
        cursor = s["end"]
    content.append(text[cursor:])
    result["content"] = re.sub(r"\s{2,}", " ", "".join(content)).strip()
    result["spans"] = spans
    return result
