"""Typed view of the plan file (`.agent/plan.md`, legacy `.agent-plan.md`) in the skills format."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from baton.limits import parse_duration

Status = Literal["open", "pending", "done", "skipped", "coach", "blocked"]
Tracking = Literal["tracked", "local", "none"]

PLAN_FILENAME = ".agent-plan.md"
PLAN_PATHS = (".agent/plan.md", PLAN_FILENAME)
PLAN_FILE = PLAN_PATHS[0]  # where baton writes new plans
AGENT_DIR = ".agent"  # local agent workspace
NOTES_FILE = "notes.md"
GLOSSARY_FILE = "GLOSSARY.md"
ADR_DIR = "adr"


def find_plan(root: Path) -> Path | None:
    """The plan file in ``root``: ``.agent/plan.md`` first, then the legacy ``.agent-plan.md``."""
    return next((root / p for p in PLAN_PATHS if (root / p).is_file()), None)


def plan_name(root: Path) -> str:
    """Relative path of the plan file in ``root`` for messages (``PLAN_FILE`` if there is none)."""
    path = find_plan(root)
    return path.relative_to(root).as_posix() if path is not None else PLAN_FILE


MARKERS: dict[str, Status] = {" ": "open", "~": "pending", "x": "done", "-": "skipped"}
# ``[c]`` (coach, the user implements it) and ``[!]`` (failed in ``/next-all``) exist in plans only:
# the roadmap keeps parsing with ``MARKERS``, and baton never writes them (``_MARKER_OF``).
PLAN_MARKERS: dict[str, Status] = {**MARKERS, "c": "coach", "!": "blocked"}
UNFINISHED: tuple[Status, ...] = ("open", "pending", "coach", "blocked")

_STEP_RE = re.compile(r"^### (\d+)\. \[(.)\](?: (.*))?$")
_STEP_LIKE_RE = re.compile(r"^### \d+\.")
_PENDING_RE = re.compile(r"^\(on ([0-9a-fA-F]+)\)\s*")
_DONE_RE = re.compile(r"^[–-] ([0-9a-fA-F]+)\s*")
_BULLET_RE = re.compile(r"^- \*\*([^*]+?):\*\*\s*(.*)$")
_MILESTONE_RE = re.compile(
    r"^(?P<id>M\d+)\s+[–-]\s+(?P<name>.*?)\s*\((?P<path>[^,()]+),\s*(?P<tracking>tracked|local)\)$"
)
_BULLET_FIELDS = {
    "why": "why",
    "changes": "changes",
    "done when": "done_when",
    "verify": "verify",
    "size": "size",
    "risk": "risk",
    "verify-timeout": "verify_timeout",
}


class PlanError(ValueError):
    """The plan file is structurally invalid."""

    def __init__(self, message: str, line: int | None = None) -> None:
        self.line = line
        super().__init__(f"line {line}: {message}" if line is not None else message)


@dataclass(frozen=True)
class MilestoneRef:
    """The ``Milestone:`` header line; ``tracking`` is ``none`` for standalone plans."""

    id: str | None
    name: str
    roadmap: str | None
    tracking: Tracking


@dataclass(frozen=True)
class Step:
    number: int
    status: Status
    message: str
    why: str = ""
    changes: str = ""
    done_when: str = ""
    verify: str = ""
    size: str | None = None
    risk: str = ""  # ``Risk`` bullet, e.g. ``high – shared parser``; shown only
    verify_timeout: float | None = None  # seconds, from the ``Verify-Timeout`` bullet
    commit: str | None = None  # hash after ``[x] –``
    pending_on: str | None = None  # hash after ``[~] (on …)``
    start_line: int = 0  # 1-based, inclusive: the ``### n.`` heading
    end_line: int = 0  # 1-based, inclusive: last line before the next heading


@dataclass(frozen=True)
class Plan:
    title: str
    created: str | None
    branch: str | None
    base: str | None
    milestone: MilestoneRef
    steps: tuple[Step, ...]
    log: tuple[str, ...] = field(default=())
    baseline: str | None = None  # ``Baseline:`` header command
    verify_timeout: float | None = None  # seconds, from the ``Verify-Timeout:`` header field


def parse_milestone(value: str) -> MilestoneRef:
    value = value.strip()
    if value.lower() in ("", "none", "-", "–"):
        return MilestoneRef(None, "", None, "none")
    m = _MILESTONE_RE.match(value)
    if m:
        return MilestoneRef(m["id"], m["name"], m["path"].strip(), cast(Tracking, m["tracking"]))
    return MilestoneRef(None, value, None, "none")


def _clean_command(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value.startswith("`") and value.endswith("`"):
        value = value[1:-1].strip()
    return value


def _seconds(value: str, line: int) -> float:
    try:
        return parse_duration(value.strip()).total_seconds()
    except ValueError as exc:
        raise PlanError(f"invalid Verify-Timeout {value.strip()!r}: {exc}", line) from None


def _parse_header(lines: list[str]) -> tuple[str, dict[str, str]]:
    title = ""
    fields: dict[str, str] = {}
    for line in lines:
        if line.startswith("# ") and not title:
            title = line[2:].removeprefix("Plan:").strip()
        elif line.startswith("## "):
            break
        else:
            for part in line.split(" · "):
                key, sep, value = part.partition(":")
                if sep and key.strip() in (
                    "Created",
                    "Branch",
                    "Base",
                    "Milestone",
                    "Baseline",
                    "Verify-Timeout",
                ):
                    fields[key.strip().lower()] = value.strip()
    return title, fields


def _parse_step(number: int, marker: str, rest: str, start: int, body: list[str], end: int) -> Step:
    status = PLAN_MARKERS[marker]
    commit = pending_on = None
    m = _PENDING_RE.match(rest) if status == "pending" else None
    if m:
        pending_on, rest = m[1], rest[m.end() :]
    m = _DONE_RE.match(rest) if status == "done" else None
    if m:
        commit, rest = m[1], rest[m.end() :]
    values: dict[str, str] = {}
    current: str | None = None
    timeout: float | None = None
    for offset, line in enumerate(body, start + 1):
        b = _BULLET_RE.match(line)
        if b:
            current = _BULLET_FIELDS.get(b[1].strip().lower())
            if current == "verify_timeout":
                timeout = _seconds(b[2], offset)
                current = None
            elif current:
                values[current] = b[2].strip()
        elif current and line.startswith((" ", "\t")) and line.strip():
            values[current] += "\n" + line.strip()
        elif not line.strip():
            continue
        else:
            current = None
    size = values.pop("size", None)
    if size is not None:
        size = size.upper() if size.upper() in ("S", "M", "L") else None
    return Step(
        number=number,
        status=status,
        message=rest.strip(),
        size=size,
        verify_timeout=timeout,
        commit=commit,
        pending_on=pending_on,
        start_line=start,
        end_line=end,
        **values,
    )


def parse_plan(text: str) -> Plan:
    lines = text.splitlines()
    steps_at = next((i for i, ln in enumerate(lines) if ln.strip() == "## Steps"), None)
    if steps_at is None:
        raise PlanError("missing '## Steps' section")

    title, fields = _parse_header(lines[:steps_at])

    section_end = next(
        (i for i in range(steps_at + 1, len(lines)) if lines[i].startswith("## ")), len(lines)
    )
    log_at = next(
        (i for i in range(steps_at + 1, len(lines)) if lines[i].strip() == "## Log"), None
    )

    headings: list[tuple[int, int, str, str]] = []  # (index, number, marker, rest)
    for i in range(steps_at + 1, section_end):
        line = lines[i]
        if _STEP_LIKE_RE.match(line):
            m = _STEP_RE.match(line)
            if not m or m[2] not in PLAN_MARKERS:
                raise PlanError(f"invalid step heading {line!r}", i + 1)
            headings.append((i, int(m[1]), m[2], m[3] or ""))

    if not headings:
        raise PlanError("'## Steps' contains no steps", steps_at + 1)

    steps: list[Step] = []
    seen: set[int] = set()
    for idx, (i, number, marker, rest) in enumerate(headings):
        if number in seen:
            raise PlanError(f"duplicate step number {number}", i + 1)
        seen.add(number)
        stop = headings[idx + 1][0] if idx + 1 < len(headings) else section_end
        steps.append(_parse_step(number, marker, rest, i + 1, lines[i + 1 : stop], stop))

    log: list[str] = []
    if log_at is not None:
        for line in lines[log_at + 1 :]:
            if line.startswith("## "):
                break
            if line.strip():
                log.append(line.strip().removeprefix("- ").strip())

    header_timeout = None
    if "verify-timeout" in fields:
        at = next(i for i, ln in enumerate(lines[:steps_at], 1) if "Verify-Timeout:" in ln)
        header_timeout = _seconds(fields["verify-timeout"], at)

    return Plan(
        title=title,
        created=fields.get("created"),
        branch=fields.get("branch"),
        base=fields.get("base"),
        milestone=parse_milestone(fields.get("milestone", "none")),
        steps=tuple(steps),
        log=tuple(log),
        baseline=_clean_command(fields.get("baseline", "")) or None,
        verify_timeout=header_timeout,
    )


_BACKTICK_RE = re.compile(r"`([^`\s]+)`")


def changed_paths(step: Step) -> list[str]:
    """Relative paths named in backticks under **Changes** (a token containing ``/`` or ``.``)."""
    found = (m.group(1).rstrip(",;:") for m in _BACKTICK_RE.finditer(step.changes))
    paths = [t for t in found if ("/" in t or "." in t) and not t.startswith(("-", "/", "~"))]
    return list(dict.fromkeys(p for p in paths if ".." not in p.split("/")))


def load_plan(path: Path) -> Plan:
    return parse_plan(path.read_text(encoding="utf-8"))


_MARKER_OF: dict[Status, str] = {status: marker for marker, status in MARKERS.items()}
_TRANSITIONS: frozenset[tuple[Status, Status]] = frozenset(
    {
        ("open", "pending"),
        ("open", "skipped"),
        ("pending", "done"),
        ("pending", "skipped"),
        ("pending", "open"),  # the commit was discarded
    }
)


def first_open_step(plan: Plan) -> Step | None:
    return next((s for s in plan.steps if s.status == "open"), None)


def hand_back_step(plan: Plan) -> Step | None:
    """The first ``[c]``/``[!]`` step before the first open step (any, if none is open)."""
    nxt = first_open_step(plan)
    return next(
        (
            s
            for s in plan.steps
            if s.status in ("coach", "blocked") and (nxt is None or s.number < nxt.number)
        ),
        None,
    )


def hand_back_text(step: Step) -> str:
    """Why baton stops at a ``[c]``/``[!]`` step, ending in one ``Next:`` line."""
    if step.status == "coach":
        return (
            f"Step {step.number} is marked [c] (coach): you implement it; nothing was started.\n"
            f"Next: finish and commit step {step.number} yourself, then mark it [x] or run `/next`."
        )
    return (
        f"Step {step.number} is marked [!] (failed in /next-all); nothing was started.\n"
        f"Next: fix step {step.number} by hand, then set its marker to [ ] or [x]."
    )


def pending_step(plan: Plan) -> Step | None:
    return next((s for s in plan.steps if s.status == "pending"), None)


def _eol(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def set_step_status(text: str, number: int, status: Status, hash: str | None = None) -> str:
    """Change one step heading in place; every other byte of ``text`` stays untouched.

    ``pending`` and ``done`` need the commit ``hash`` (HEAD at marking time / the new commit).
    """
    step = next((s for s in parse_plan(text).steps if s.number == number), None)
    if step is None:
        raise PlanError(f"no step {number}")
    if (step.status, status) not in _TRANSITIONS:
        raise PlanError(
            f"step {number}: cannot change status from {step.status} to {status}", step.start_line
        )
    if status in ("pending", "done") and not hash:
        raise PlanError(f"step {number}: a commit hash is required for status {status}")

    suffix = {"pending": f" (on {hash})", "done": f" – {hash}"}.get(status, "")
    lines = text.splitlines(keepends=True)
    old = lines[step.start_line - 1]
    eol = old[len(old.rstrip("\r\n")) :]
    lines[step.start_line - 1] = (
        f"### {number}. [{_MARKER_OF[status]}]{suffix} {step.message}".rstrip() + eol
    )
    return "".join(lines)


def append_bullet(text: str, section: str, line: str) -> str:
    """Append ``- <line>`` to the ``## <section>`` section, creating it at the end if missing."""
    heading = f"## {section}"
    eol = _eol(text)
    entry = f"- {line.strip()}{eol}"
    lines = text.splitlines(keepends=True)
    at = next((i for i, ln in enumerate(lines) if ln.strip() == heading), None)
    if at is None:
        sep = "" if not text or text.endswith(eol) else eol
        return f"{text}{sep}{eol}{heading}{eol}{entry}"

    end = next((i for i in range(at + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    last = next((i for i in range(end - 1, at, -1) if lines[i].strip()), at)
    if not lines[last].endswith(("\n", "\r")):
        lines[last] += eol
    lines.insert(last + 1, entry)
    return "".join(lines)


def append_log(text: str, line: str) -> str:
    """Append ``- <line>`` to the ``## Log`` section, creating it at the end if missing."""
    return append_bullet(text, "Log", line)


def save_plan(path: Path, text: str) -> None:
    """Write ``text`` back after checking that it still parses."""
    parse_plan(text)
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(text)
