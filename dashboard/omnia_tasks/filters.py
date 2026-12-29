"""Local evaluator for Todoist filter queries.

Supports the operators ``|`` ``&`` ``!`` ``( )`` and ``,`` (separate result groups) with
these terms (case-insensitive): ``today`` ``tomorrow`` ``yesterday`` ``overdue``/``od``
``no date`` ``no time`` ``recurring`` ``no labels`` ``subtask`` ``view all``/``all``
``p1``–``p4`` / ``priority N`` / ``no priority`` ``N days`` / ``next N days`` / ``-N days``
``next week`` ``#Project`` ``##Project`` (with subprojects) ``#Parent/Child``
``/Section`` ``@label`` (``*`` wildcard) ``search: text`` ``due before: <date>``
``due after: <date>`` ``due: <date>`` / ``date: <date>`` and bare date phrases
(``Oct 20``, ``friday``, ``2026-10-20``). Unknown terms match nothing and are reported.
"""
from __future__ import annotations

import fnmatch
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

from .nlp import resolve_date


class FilterError(ValueError):
    pass


def item_due_date(item: dict[str, Any]) -> Optional[date]:
    due = item.get("due") or {}
    raw = due.get("date")
    if not raw:
        return None
    if raw.endswith("Z"):
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone().date()
        except ValueError:
            return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def item_due_datetime(item: dict[str, Any]) -> Optional[datetime]:
    due = item.get("due") or {}
    raw = due.get("date") or ""
    if "T" not in raw:
        return None
    try:
        if raw.endswith("Z"):
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
        return datetime.fromisoformat(raw).replace(tzinfo=None)
    except ValueError:
        return None


def is_overdue(item: dict[str, Any], today: date, now: Optional[datetime] = None) -> bool:
    d = item_due_date(item)
    if d is None:
        return False
    if d < today:
        return True
    dt = item_due_datetime(item)
    return bool(dt and d == today and now and dt < now)


def _tokenize(query: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    i, buf = 0, []

    def flush() -> None:
        text = "".join(buf).strip()
        if text:
            tokens.append(("term", text))
        buf.clear()

    while i < len(query):
        c = query[i]
        if c in "|&(),":
            flush()
            tokens.append((c, c))
        elif c == "!" and not "".join(buf).strip():
            flush()
            tokens.append(("!", "!"))
        elif c == "\\" and i + 1 < len(query):
            buf.append(query[i + 1])
            i += 1
        else:
            buf.append(c)
        i += 1
    flush()
    return tokens


Pred = Callable[[dict[str, Any]], bool]


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]], term_fn: Callable[[str], Pred]):
        self.tokens, self.pos, self.term_fn = tokens, 0, term_fn

    def peek(self) -> Optional[str]:
        return self.tokens[self.pos][0] if self.pos < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def groups(self) -> list[Pred]:
        out = [self.or_()]
        while self.peek() == ",":
            self.take()
            out.append(self.or_())
        if self.peek() is not None:
            raise FilterError(f"Unexpected {self.tokens[self.pos][1]!r}")
        return out

    def or_(self) -> Pred:
        parts = [self.and_()]
        while self.peek() == "|":
            self.take()
            parts.append(self.and_())
        return parts[0] if len(parts) == 1 else (lambda it, ps=parts: any(p(it) for p in ps))

    def and_(self) -> Pred:
        parts = [self.not_()]
        while self.peek() == "&":
            self.take()
            parts.append(self.not_())
        return parts[0] if len(parts) == 1 else (lambda it, ps=parts: all(p(it) for p in ps))

    def not_(self) -> Pred:
        if self.peek() == "!":
            self.take()
            inner = self.not_()
            return lambda it: not inner(it)
        return self.atom()

    def atom(self) -> Pred:
        kind = self.peek()
        if kind == "(":
            self.take()
            inner = self.or_()
            if self.peek() != ")":
                raise FilterError("Missing closing parenthesis")
            self.take()
            return inner
        if kind == "term":
            return self.term_fn(self.take()[1])
        raise FilterError("Expected a filter term" if kind is None else f"Unexpected {self.tokens[self.pos][1]!r}")


class FilterContext:
    def __init__(self, projects: list[dict], sections: list[dict], today: Optional[date] = None,
                 now: Optional[datetime] = None, start_day: int = 1):
        self.projects = [p for p in projects if not p.get("is_deleted")]
        self.sections = [s for s in sections if not s.get("is_deleted")]
        self.today = today or date.today()
        self.now = now or datetime.now()
        self.start_day = start_day
        self.by_id = {p["id"]: p for p in self.projects}
        self.children: dict[Optional[str], list[str]] = {}
        for p in self.projects:
            self.children.setdefault(p.get("parent_id"), []).append(p["id"])
        self.warnings: list[str] = []

    def descendants(self, pid: str) -> set[str]:
        out, stack = set(), [pid]
        while stack:
            cur = stack.pop()
            if cur in out:
                continue
            out.add(cur)
            stack.extend(self.children.get(cur, []))
        return out

    def find_projects(self, name: str) -> list[dict]:
        name = name.strip().lower()
        exact = [p for p in self.projects if p["name"].strip().lower() == name]
        if exact:
            return exact
        if "*" in name:
            return [p for p in self.projects if fnmatch.fnmatch(p["name"].lower(), name)]
        if "/" in name:  # Parent/Child path
            parts = [x.strip() for x in name.split("/")]
            candidates = [p for p in self.projects if p["name"].strip().lower() == parts[-1]]
            for p in candidates:
                chain, cur = [], p
                while cur:
                    chain.append(cur["name"].strip().lower())
                    cur = self.by_id.get(cur.get("parent_id"))
                if chain[: len(parts)] == list(reversed(parts)):
                    return [p]
        return []

    def term(self, raw: str) -> Pred:
        t = re.sub(r"\s+", " ", raw.strip())
        low = t.lower()
        today = self.today

        if low in ("view all", "all", "*"):
            return lambda it: True
        if low in ("today", "tod"):
            return lambda it: item_due_date(it) == today
        if low in ("tomorrow", "tom", "tmr"):
            return lambda it: item_due_date(it) == today + timedelta(days=1)
        if low == "yesterday":
            return lambda it: item_due_date(it) == today - timedelta(days=1)
        if low in ("overdue", "od", "over due"):
            return lambda it: is_overdue(it, today, self.now)
        if low in ("no date", "no due date"):
            return lambda it: item_due_date(it) is None
        if low == "no time":
            return lambda it: item_due_date(it) is not None and item_due_datetime(it) is None
        if low == "recurring":
            return lambda it: bool((it.get("due") or {}).get("is_recurring"))
        if low == "no labels":
            return lambda it: not it.get("labels")
        if low == "subtask":
            return lambda it: bool(it.get("parent_id"))
        if low in ("shared", "assigned", "assigned to: me", "assigned to: others", "assigned by: me"):
            return lambda it: False
        m = re.fullmatch(r"(?:p|priority\s*)([1-4])", low)
        if m:
            api = 5 - int(m.group(1))
            return lambda it: int(it.get("priority") or 1) == api
        if low == "no priority":
            return lambda it: int(it.get("priority") or 1) == 1
        m = re.fullmatch(r"(?:next\s+)?(\d+)\s+days?", low)
        if m:
            n = int(m.group(1))
            end = today + timedelta(days=n)
            return lambda it: (d := item_due_date(it)) is not None and today <= d < end
        m = re.fullmatch(r"-(\d+)\s+days?", low)
        if m:
            start = today - timedelta(days=int(m.group(1)))
            return lambda it: (d := item_due_date(it)) is not None and start <= d < today
        if low == "next week":
            wd = (self.start_day - 1) % 7
            start = today + timedelta(days=((wd - today.weekday()) % 7) or 7)
            end = start + timedelta(days=7)
            return lambda it: (d := item_due_date(it)) is not None and start <= d < end
        m = re.fullmatch(r"search:\s*(.+)", t, re.IGNORECASE)
        if m:
            needle = m.group(1).strip().lower()
            if "*" in needle:
                return lambda it: fnmatch.fnmatch((it.get("content") or "").lower(), f"*{needle}*")
            return lambda it: needle in (it.get("content") or "").lower()
        m = re.fullmatch(r"(due before|due after|due|date before|date after|date):\s*(.+)", low)
        if m:
            target = self._date(m.group(2))
            if target is None:
                return self._unknown(raw)
            op = m.group(1)
            if op.endswith("before"):
                return lambda it: (d := item_due_date(it)) is not None and d < target
            if op.endswith("after"):
                return lambda it: (d := item_due_date(it)) is not None and d > target
            return lambda it: item_due_date(it) == target
        if t.startswith("##"):
            ids: set[str] = set()
            for p in self.find_projects(t[2:]):
                ids |= self.descendants(p["id"])
            if not ids:
                return self._unknown(raw, "No project")
            return lambda it: it.get("project_id") in ids
        if t.startswith("#"):
            name = t[1:]
            found = self.find_projects(name)
            if found:
                ids = {p["id"] for p in found}
                return lambda it: it.get("project_id") in ids
            if "/" in name:  # #Project/Section
                pname, sname = name.split("/", 1)
                projs = {p["id"] for p in self.find_projects(pname)}
                secs = {s["id"] for s in self.sections if s.get("project_id") in projs
                        and s["name"].strip().lower() == sname.strip().lower()}
                if secs:
                    return lambda it: it.get("section_id") in secs
            return self._unknown(raw, "No project")
        if t.startswith("/"):
            sname = t[1:].strip().lower()
            if sname == "*":
                return lambda it: bool(it.get("section_id"))
            secs = {s["id"] for s in self.sections
                    if fnmatch.fnmatch(s["name"].strip().lower(), sname) or s["name"].strip().lower() == sname}
            return lambda it: it.get("section_id") in secs
        if t.startswith("@"):
            pat = t[1:].strip().lower()
            if "*" in pat:
                return lambda it: any(fnmatch.fnmatch(l.lower(), pat) for l in it.get("labels") or [])
            return lambda it: pat in [l.lower() for l in it.get("labels") or []]
        target = self._date(low)
        if target is not None:
            return lambda it: item_due_date(it) == target
        return self._unknown(raw)

    def _date(self, phrase: str) -> Optional[date]:
        r = resolve_date(phrase, self.today, self.start_day)
        return date.fromisoformat(r["date"]) if r and r.get("date") else None

    def _unknown(self, raw: str, why: str = "Unknown filter term") -> Pred:
        self.warnings.append(f"{why}: {raw.strip()}")
        return lambda it: False


def compile_filter(query: str, ctx: FilterContext) -> list[Pred]:
    tokens = _tokenize(query or "")
    if not tokens:
        raise FilterError("Empty filter")
    return _Parser(tokens, ctx.term).groups()


def evaluate(query: str, items: list[dict], ctx: FilterContext) -> dict[str, Any]:
    """Return ``{groups: [{query, item_ids}], warnings}`` for the active items."""
    groups = compile_filter(query, ctx)
    labels = [part.strip() for part in _split_top_level_commas(query)]
    active = [it for it in items if not it.get("checked") and not it.get("is_deleted")]
    out = []
    for idx, pred in enumerate(groups):
        out.append({"query": labels[idx] if idx < len(labels) else query,
                    "item_ids": [it["id"] for it in active if pred(it)]})
    return {"groups": out, "warnings": list(dict.fromkeys(ctx.warnings))}


def _split_top_level_commas(query: str) -> list[str]:
    parts, depth, buf = [], 0, []
    for c in query:
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        if c == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(c)
    parts.append("".join(buf))
    return parts
