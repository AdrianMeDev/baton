"""Milestone reports and pull request publication."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from baton.git import _git
from baton.plan import (
    AGENT_DIR,
    NOTES_FILE,
    PLAN_FILE,
    UNFINISHED,
    Plan,
    PlanError,
    Step,
    find_plan,
    parse_plan,
)
from baton.repair import parse_repair_log
from baton.review import SEVERITIES


@dataclass(frozen=True)
class Report:
    title: str
    body: str
    blockers: tuple[str, ...]


@dataclass(frozen=True)
class _Collected:
    intro: str
    summary: list[str]
    commands: dict[str, bool]
    rows: list[str]
    findings: list[str]
    reviewers: list[str]
    open_items: list[str]


@dataclass(frozen=True)
class _StepReview:
    row: str
    blockers: list[str]
    verify: tuple[str, bool] | None = None
    reviewer: str | None = None
    findings: list[str] = field(default_factory=list)


def milestone_report(repo: Path, text: str, notes_repo: Path | None = None) -> Report:
    """Resolve completed steps and bind recorded reviews to exact commit trees.

    Notes are read from ``notes_repo`` (default ``repo``): the local, untracked
    ``.agent/notes.md`` lives in the checkout the user works in, not in a worktree.
    """
    plan: Plan = parse_plan(text)
    if any(s.status in UNFINISHED for s in plan.steps):
        raise PlanError("Complete or skip every step before publishing")
    if not plan.base:
        raise PlanError("Plan requires a Base commit")
    base = _git(repo, "rev-parse", "--verify", f"{plan.base}^{{commit}}").strip()
    _git(repo, "merge-base", "--is-ancestor", base, "HEAD")
    commits = _git(repo, "rev-list", "--reverse", f"{base}..HEAD").splitlines()
    evidence = _parse_evidence(plan)
    goal = re.search(r"^## Goal\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    blockers = []
    covered = []
    summary: list[str] = []
    commands: dict[str, bool] = {}
    rows: list[str] = []
    findings_out: list[str] = []
    reviewers: list[str] = []
    open_items: list[str] = []
    for step in plan.steps:
        if step.status == "skipped":
            open_items.append(f"Step {step.number} skipped: {step.message}")
            continue
        if not step.commit:
            blockers.append(f"Step {step.number}: missing commit")
            continue
        commit = _git(repo, "rev-parse", "--verify", f"{step.commit}^{{commit}}").strip()
        if commit not in commits:
            raise PlanError(f"Step {step.number} commit is outside the milestone")
        covered.append(commit)
        subject = _git(repo, "log", "-1", "--format=%s", commit).strip()
        summary.append(
            f"- `{commit[:7]}` {subject}" + (f" \u2013 {_code(step.why)}" if step.why else "")
        )
        if step.risk.startswith("high"):
            open_items.append(
                f"Step {step.number} Risk high: {step.risk.removeprefix('high').lstrip(' \u2013-')}"
            )
        review = _review_step(repo, step, evidence.get(step.number), commit)
        rows.append(review.row)
        blockers += review.blockers
        if review.verify:
            command, passed = review.verify
            commands[command] = commands.get(command, True) and passed
        if review.reviewer:
            reviewers.append(review.reviewer)
        findings_out += review.findings
    if len(covered) != len(set(covered)) or set(covered) != set(commits):
        blockers.append("Milestone contains commits without distinct step reviews")
    open_items += _repair_items(plan)
    notes = _notes_since(notes_repo or repo, plan.created)
    if notes:
        word = "entry" if len(notes) == 1 else "entries"
        where = "local `.agent/notes.md`"
        open_items.append(f"Notes: {len(notes)} {word} in {where} since the plan was created")
    open_items += [f"Merge blocker: {b}" for b in blockers]
    collected = _Collected(
        intro=goal[1].strip() if goal else plan.title,
        summary=summary,
        commands=commands,
        rows=rows,
        findings=findings_out,
        reviewers=reviewers,
        open_items=open_items,
    )
    return Report(plan.title, _render_body(collected), tuple(blockers))


def _parse_evidence(plan: Plan) -> dict[int, dict]:
    """Collect the recorded review evidence per step number from the plan log."""
    evidence = {}
    for entry in plan.log:
        if entry.startswith("baton-evidence: "):
            try:
                item = json.loads(entry.removeprefix("baton-evidence: "))
                evidence[item["step"]] = item
            except (ValueError, KeyError, TypeError) as exc:
                raise PlanError("Invalid baton review evidence") from exc
    return evidence


def _repair_items(plan: Plan) -> list[str]:
    """Open-item lines for every plan repair recorded in the log."""
    items: list[str] = []
    for repair in (r for r in map(parse_repair_log, plan.log) if r is not None):
        items += [
            f"Plan repair, step {repair.step}: {repair.reason}",
            f"  - was: {repair.old}",
            f"  - now: {repair.new}",
        ]
    return items


def _code(text: str) -> str:
    """Render untrusted ``text`` as one inline code span (no markdown, links or mentions)."""
    flat = " ".join(str(text).split())
    longest = max((len(run) for run in re.findall(r"`+", flat)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if flat.startswith("`") or flat.endswith("`") else ""
    return f"{fence}{pad}{flat}{pad}{fence}"


def _review_step(repo: Path, step: Step, item: object, commit: str) -> _StepReview:
    """Judge one step's recorded review evidence against its commit."""
    unknown = f"| {step.number} | unknown | unknown | unknown |"
    valid = False
    if isinstance(item, dict) and item.get("version") == 1:
        tree = _git(repo, "rev-parse", f"{commit}^{{tree}}").strip()
        parent = _git(repo, "rev-parse", f"{commit}^").strip()
        valid = item.get("tree") == tree and item.get("parent") == parent
    if not valid or not isinstance(item, dict):
        return _StepReview(unknown, [f"Step {step.number}: missing or stale review evidence"])
    verify = item.get("verify", {})
    passed = bool(verify.get("passed"))
    blockers = []
    if not verify.get("verified") or not passed:
        blockers.append(f"Step {step.number}: checks unknown or failed")
    result = (verify.get("command", ""), passed)
    findings = item.get("findings")
    if not item.get("reviewer") or not isinstance(findings, list):
        blockers.append(f"Step {step.number}: review unknown")
        return _StepReview(unknown, blockers, verify=result)
    counts = [sum(f["severity"] == sev for f in findings) for sev in SEVERITIES]
    lines = []
    for finding in findings:
        if finding["severity"] in ("critical", "warning"):
            where = f"{finding.get('path') or ''}:{finding.get('line') or ''}".strip(":")
            lines.append(
                f"- Step {step.number} {finding['severity']}: "
                f"{_code(finding['message'])}" + (f" ({_code(where)})" if where else "")
            )
        if finding["severity"] == "critical":
            blockers.append(f"Step {step.number}: critical finding")
    return _StepReview(
        f"| {step.number} | " + " | ".join(map(str, counts)) + " |",
        blockers,
        verify=result,
        reviewer=item["reviewer"].get("name", "unknown"),
        findings=lines,
    )


def _render_body(c: _Collected) -> str:
    """Lay out the collected evidence in the PR-FORMAT sections."""
    lines = ["## Summary", c.intro, "", *c.summary, ""]
    lines += ["## Testing"]
    lines += [
        f"- `{cmd}` \u2192 " + ("passed" if ok else "unknown or failed")
        for cmd, ok in c.commands.items()
    ]
    lines += ["", "## Review"]
    if c.reviewers:
        lines.append("Independent reviewer: " + ", ".join(dict.fromkeys(c.reviewers)))
    lines += ["| Step | critical | warning | informational |", "|---|---|---|---|", *c.rows]
    lines += ["", *c.findings] if c.findings else []
    lines += ["", "## Open"]
    lines += [x if x.startswith("  ") else f"- {x}" for x in c.open_items] or ["- none"]
    return "\n".join(lines) + "\n"


def _notes_since(repo: Path, created: str | None) -> list[str]:
    """Headings of ``.agent/notes.md`` entries dated on or after ``created``."""
    notes = repo / AGENT_DIR / NOTES_FILE
    if not created or not notes.is_file():
        return []
    found = []
    for heading in re.findall(r"^## (\d{4}-\d{2}-\d{2}\b.*)$", notes.read_text("utf-8"), re.M):
        if heading[:10] >= created:
            found.append(heading)
    return found


def _plan_file(repo: Path) -> Path:
    """The plan file of ``repo``; a missing one yields the default path so reading it fails."""
    return find_plan(repo) or repo / PLAN_FILE


def run_pr(
    repo: Path,
    *,
    merge: bool = False,
    out=None,
    stop_requested: Callable[[], bool] | None = None,
) -> int:
    """Publish the existing milestone checkout without switching the user's branch."""
    import sys

    from baton.forge import ForgeError, origin_repository, publish
    from baton.git import (
        GitError,
        current_branch,
        dirty_paths,
        head,
        milestone_branch,
        push,
        worktree_paths,
    )

    out = out or sys.stdout
    url = None
    notes_repo = repo
    try:
        plan = parse_plan(_plan_file(repo).read_text(encoding="utf-8"))
        branch = milestone_branch(plan)
        if current_branch(repo) != branch:
            candidates = [p for p in worktree_paths(repo) if current_branch(p) == branch]
            if len(candidates) != 1:
                raise PlanError(f"Run from milestone branch {branch} or its registered worktree")
            repo = candidates[0]
        text = _plan_file(repo).read_text(encoding="utf-8")
        plan = parse_plan(text)
        if current_branch(repo) != milestone_branch(plan):
            raise PlanError("Worktree plan does not match its milestone branch")
        if not plan.branch or plan.branch == branch:
            raise PlanError("Plan Branch must name the starting base branch")
        if dirty_paths(repo):
            raise PlanError("Commit or discard milestone changes before publishing")
        report = milestone_report(repo, text, notes_repo)
        revision = head(repo, short=False)
        target = origin_repository(repo)
        # Inspect an existing merged PR before pushing: reruns must recognize it.
        from baton.forge import gh

        existing = json.loads(
            gh(
                repo,
                "pr",
                "list",
                "--repo",
                target,
                "--base",
                plan.branch,
                "--head",
                branch,
                "--state",
                "merged",
                "--json",
                "url,state,headRefOid",
            )
        )
        if existing:
            if len(existing) != 1 or existing[0]["headRefOid"] != revision:
                raise PlanError("Merged PR does not cover the current milestone revision")
            print(f"Already merged: {existing[0]['url']}", file=out)
            return 0
        if stop_requested is not None and stop_requested():
            raise PlanError("stop requested before publication")
        push(repo, branch)
        if stop_requested is not None and stop_requested():
            raise PlanError("stop requested before publication")
        result = publish(repo, target, plan.branch, branch, report.title, report.body)
        url = result["url"]
        print(url, file=out)
        if result["state"] == "MERGED":
            if result.get("headRefOid") != revision:
                raise PlanError("Merged PR does not cover the current revision")
            return 0
        if merge:
            if report.blockers:
                raise PlanError("; ".join(report.blockers))
            from baton.forge import merge_when_ready

            if stop_requested is None:
                merge_when_ready(repo, target, url, revision)
            else:
                merge_when_ready(repo, target, url, revision, stop_requested=stop_requested)
            print(f"Merged: {url}", file=out)
        return 0
    except (PlanError, GitError, ForgeError, OSError, ValueError, KeyError) as exc:
        print(f"{url + ': ' if url else ''}Stopped: {exc}", file=out)
        return 1
