"""A dedicated git worktree per milestone branch, so the user's checkout stays untouched."""

from __future__ import annotations

import shutil
from pathlib import Path

from baton.git import (
    GitError,
    branch_exists,
    milestone_branch,
    worktree_add,
    worktree_path_for,
    worktree_paths,
)
from baton.plan import ADR_DIR, AGENT_DIR, GLOSSARY_FILE, NOTES_FILE, Plan, find_plan


def find_worktree(repo: Path, plan: Plan) -> Path | None:
    """The existing worktree of the plan's milestone branch, or ``None``."""
    path = worktree_path_for(repo, milestone_branch(plan))
    try:
        registered = {p.resolve() for p in worktree_paths(repo)}
    except GitError:
        return None
    return path if path.resolve() in registered and path.is_dir() else None


def ensure_worktree(repo: Path, plan: Plan) -> tuple[Path, bool]:
    """Locate or create the worktree for the plan's milestone branch.

    Returns ``(path, created)``. On creation the plan file is copied in; on reuse the
    worktree's copy stays authoritative. Raises ``GitError`` when git refuses, for example
    because the branch is checked out elsewhere.
    """
    branch = milestone_branch(plan)
    existing = find_worktree(repo, plan)
    if existing is not None:
        return existing, False
    path = worktree_path_for(repo, branch)
    if path.exists():
        raise GitError(f"{path} exists but is not a worktree of {repo}; remove it and retry")
    worktree_add(repo, path, branch, create=not branch_exists(repo, branch))
    source = find_plan(repo)
    if source is None:
        raise GitError(f"no plan file in {repo}")
    target = path / source.relative_to(repo)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    _copy_context(repo, path)
    return path, True


def _copy_context(repo: Path, worktree: Path) -> None:
    """Copy the glossary and ADRs (read-only context for agents) into a new worktree."""
    glossary = repo / AGENT_DIR / GLOSSARY_FILE
    if glossary.is_file():
        (worktree / AGENT_DIR).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(glossary, worktree / AGENT_DIR / GLOSSARY_FILE)
    adr = repo / AGENT_DIR / ADR_DIR
    if adr.is_dir():
        shutil.copytree(adr, worktree / AGENT_DIR / ADR_DIR, dirs_exist_ok=True)


def mirror_plan(worktree: Path, repo: Path) -> None:
    """Copy the plan file back and append new notes so `baton status` in `repo` stays accurate."""
    mirror_notes(worktree, repo)
    source = find_plan(worktree)
    if source is None:
        return
    target = repo / source.relative_to(worktree)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.is_file() or source.read_bytes() != target.read_bytes():
        shutil.copyfile(source, target)


def _note_entries(text: str) -> list[str]:
    """Split notes into entries, each starting at a ``## `` heading line."""
    entries: list[str] = []
    for line in text.splitlines():
        if line.startswith("## ") or not entries:
            entries.append(line)
        else:
            entries[-1] += "\n" + line
    return [e.strip() for e in entries if e.strip()]


def mirror_notes(worktree: Path, repo: Path) -> None:
    """Append notes entries written in the worktree that ``repo`` does not have yet.

    The user's own ``notes.md`` is never overwritten or reordered, only appended to.
    """
    source = worktree / AGENT_DIR / NOTES_FILE
    if not source.is_file():
        return
    target = repo / AGENT_DIR / NOTES_FILE
    existing = target.read_text(encoding="utf-8") if target.is_file() else ""
    new = [e for e in _note_entries(source.read_text(encoding="utf-8")) if e not in existing]
    if not new:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    head = existing.rstrip("\n")
    target.write_text((head + "\n\n" if head else "") + "\n\n".join(new) + "\n", encoding="utf-8")
