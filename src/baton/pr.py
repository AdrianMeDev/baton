"""Milestone reports and pull request publication."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from baton.git import _git
from baton.plan import NO_PLAN, UNFINISHED, Plan, PlanError, find_plan, parse_plan
from baton.repair import parse_repair_log


@dataclass(frozen=True)
class Report:
    title: str
    body: str
    blockers: tuple[str, ...]


def milestone_report(repo: Path, text: str) -> Report:
    """Resolve completed steps and bind recorded reviews to exact commit trees."""
    plan: Plan = parse_plan(text)
    if any(s.status in UNFINISHED for s in plan.steps):
        raise PlanError("Complete or skip every step before publishing")
    if not plan.base:
        raise PlanError("Plan requires a Base commit")
    base = _git(repo, "rev-parse", "--verify", f"{plan.base}^{{commit}}").strip()
    _git(repo, "merge-base", "--is-ancestor", base, "HEAD")
    commits = _git(repo, "rev-list", "--reverse", f"{base}..HEAD").splitlines()
    evidence = {}
    for entry in plan.log:
        if entry.startswith("baton-evidence: "):
            try:
                item = json.loads(entry.removeprefix("baton-evidence: "))
                evidence[item["step"]] = item
            except (ValueError, KeyError, TypeError) as exc:
                raise PlanError("Invalid baton review evidence") from exc
    goal = re.search(r"^## Goal\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    lines = ["## Goal", goal[1].strip() if goal else plan.title, "", "## Steps"]
    blockers = []
    covered = []
    for step in plan.steps:
        lines += [f"\n### {step.number}. {step.message}", f"Status: {step.status}"]
        if step.status == "skipped":
            continue
        if not step.commit:
            blockers.append(f"Step {step.number}: missing commit")
            continue
        commit = _git(repo, "rev-parse", "--verify", f"{step.commit}^{{commit}}").strip()
        if commit not in commits:
            raise PlanError(f"Step {step.number} commit is outside the milestone")
        covered.append(commit)
        lines.append(f"Commit: {commit}")
        item = evidence.get(step.number)
        valid = False
        if isinstance(item, dict) and item.get("version") == 1:
            tree = _git(repo, "rev-parse", f"{commit}^{{tree}}").strip()
            parent = _git(repo, "rev-parse", f"{commit}^").strip()
            valid = item.get("tree") == tree and item.get("parent") == parent
        if not valid:
            lines.append("Checks and review: unknown (missing or stale evidence)")
            blockers.append(f"Step {step.number}: missing or stale review evidence")
            continue
        verify = item.get("verify", {})
        lines.append(
            f"Check: `{verify.get('command', '')}` — "
            + ("passed" if verify.get("passed") else "unknown or failed")
        )
        if not verify.get("verified") or not verify.get("passed"):
            blockers.append(f"Step {step.number}: checks unknown or failed")
        findings = item.get("findings")
        if not item.get("reviewer") or not isinstance(findings, list):
            blockers.append(f"Step {step.number}: review unknown")
            lines.append("Independent review: unknown")
            continue
        lines.append(f"Independent reviewer: {item['reviewer'].get('name', 'unknown')}")
        for finding in findings:
            lines.append(
                f"- {finding['severity']}: {finding['message']} "
                f"({finding.get('path') or ''}:{finding.get('line') or ''})"
            )
            if finding["severity"] == "critical":
                blockers.append(f"Step {step.number}: critical finding")
        if not findings:
            lines.append("No findings.")
    if len(covered) != len(set(covered)) or set(covered) != set(commits):
        blockers.append("Milestone contains commits without distinct step reviews")
    repairs = [r for r in map(parse_repair_log, plan.log) if r is not None]
    if repairs:
        lines += ["", "## Plan repairs"]
        for repair in repairs:
            lines += [
                f"- Step {repair.step}: {repair.reason}",
                f"  - was: {repair.old}",
                f"  - now: {repair.new}",
            ]
    lines += ["", "## Automatic merge", "\n".join(f"- {b}" for b in blockers) or "Eligible"]
    return Report(plan.title, "\n".join(lines) + "\n", tuple(blockers))


def _plan_file(repo: Path) -> Path:
    """The plan file of ``repo``; a missing one yields the default path so reading it fails."""
    return find_plan(repo) or repo / NO_PLAN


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
        report = milestone_report(repo, text)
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
