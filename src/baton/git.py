"""Thin wrappers around the ``git`` CLI (no dependencies)."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from baton.plan import PLAN_FILENAME, Plan

AGENT_DIR = ".agent/"
DEFAULT_IGNORE = (PLAN_FILENAME, AGENT_DIR)


def is_ignored(path: str, ignore: tuple[str, ...] = DEFAULT_IGNORE) -> bool:
    """Whether ``path`` equals an ``ignore`` entry or lies below one that ends with ``/``."""
    return any(path == i or (i.endswith("/") and path.startswith(i)) for i in ignore)


class GitError(RuntimeError):
    """A git command failed or ``repo`` is not a git repository."""


def _git(repo: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitError("git is not installed or not on PATH") from exc
    except NotADirectoryError as exc:
        raise GitError(f"not a directory: {repo}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise GitError(f"git {' '.join(args)} failed in {repo}: {detail}")
    return proc.stdout


def is_repo(repo: Path) -> bool:
    try:
        return _git(repo, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except GitError:
        return False


def main_root(path: Path) -> Path:
    """The main checkout's root for ``path``, also from a linked worktree or a subdirectory.

    Outside a git repository ``path`` is returned unchanged so callers report their own error.
    """
    try:
        common = Path(_git(path, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        if common.name == ".git":
            return common.parent
        return Path(_git(path, "rev-parse", "--show-toplevel").strip())
    except GitError:
        return path


def head(repo: Path, *, short: bool = True) -> str:
    """The commit hash of HEAD (abbreviated by default)."""
    if not is_repo(repo):
        raise GitError(f"not a git repository: {repo}")
    args = ["rev-parse", "--verify", "--quiet"]
    if short:
        args.append("--short")
    try:
        return _git(repo, *args, "HEAD").strip()
    except GitError as exc:
        raise GitError(f"repository has no commits yet: {repo}") from exc


def dirty_paths(repo: Path, ignore: tuple[str, ...] = DEFAULT_IGNORE) -> list[str]:
    """Paths with uncommitted changes (staged, unstaged, untracked), minus ``ignore``.

    Paths are relative to the repository root, as printed by ``git status``.
    """
    if not is_repo(repo):
        raise GitError(f"not a git repository: {repo}")
    out = _git(repo, "status", "--porcelain", "-z", "--untracked-files=all")
    entries = out.split("\0")
    paths: list[str] = []
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC":  # the next entry is the rename/copy source
            i += 1
    return [p for p in paths if not is_ignored(p, ignore)]


def handoff_context(repo: Path) -> str:
    """Read staged and unstaged patches plus untracked paths without changing git state."""
    staged = _git(repo, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary")
    unstaged = _git(repo, "diff", "--no-ext-diff", "--no-textconv", "--binary")
    untracked = _git(repo, "ls-files", "--others", "--exclude-standard", "-z")
    # repr keeps paths with newlines or other unusual characters unambiguous.
    paths = "\n".join(repr(path) for path in untracked.split("\0") if path)
    return (
        f"Staged diff:\n{staged or '(none)'}\n"
        f"Unstaged diff:\n{unstaged or '(none)'}\n"
        f"Untracked paths (read these files in the working tree):\n{paths or '(none)'}\n"
    )


def is_tracked(repo: Path, path: str) -> bool:
    """Whether ``path`` (relative to the repository root) is tracked by git."""
    try:
        _git(repo, "ls-files", "--error-unmatch", "--", path)
    except GitError:
        return False
    return True


def ignored_paths(repo: Path, paths: list[str]) -> list[str]:
    """``git check-ignore -v`` lines (``source:line:pattern<TAB>path``) for the ignored ``paths``.

    Tracked files are never reported, since git does not ignore them.
    """
    if not paths:
        return []
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "check-ignore", "-v", "--", *paths],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitError("git is not installed or not on PATH") from exc
    if proc.returncode not in (0, 1):  # 1: none of the paths is ignored
        raise GitError(f"git check-ignore failed in {repo}: {proc.stderr.strip()}")
    return proc.stdout.splitlines()


def ensure_excluded(repo: Path, pattern: str = PLAN_FILENAME) -> bool:
    """Append ``pattern`` to ``.git/info/exclude`` unless listed; True if the file changed."""
    exclude = Path(_git(repo, "rev-parse", "--git-path", "info/exclude").strip())
    if not exclude.is_absolute():
        exclude = repo / exclude
    text = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    if pattern in (line.strip() for line in text.splitlines()):
        return False
    exclude.parent.mkdir(parents=True, exist_ok=True)
    sep = "" if not text or text.endswith("\n") else "\n"
    exclude.write_text(f"{text}{sep}{pattern}\n", encoding="utf-8")
    return True


_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def branch_slug(text: str) -> str:
    """Lowercase ``text``; umlauts become ``ae/oe/ue/ss``, other non-alphanumerics ``-``."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower().translate(_UMLAUTS))
    return slug.strip("-")


def milestone_branch(plan: Plan) -> str:
    """``baton/m<n>-<slug>`` for a milestone plan, ``baton/<slug of title>`` otherwise."""
    ref = plan.milestone
    if ref.id and ref.name:
        return f"baton/{ref.id.lower()}-{branch_slug(ref.name)}"
    return f"baton/{branch_slug(plan.title)}"


def current_branch(repo: Path) -> str | None:
    """The checked-out branch name, or ``None`` for a detached HEAD."""
    if not is_repo(repo):
        raise GitError(f"not a git repository: {repo}")
    return _git(repo, "branch", "--show-current").strip() or None


def branch_exists(repo: Path, branch: str) -> bool:
    try:
        _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    except GitError:
        return False
    return True


def switch_branch(repo: Path, branch: str, *, create: bool = False) -> None:
    """Switch to ``branch``; ``create`` branches it off the current HEAD first."""
    if create:
        _git(repo, "switch", "-c", branch)
    else:
        _git(repo, "switch", branch)


def commit_all(repo: Path, message: str, ignore: tuple[str, ...] = DEFAULT_IGNORE) -> str:
    """Stage everything except ``ignore``, commit with ``message``, return the short hash.

    Hooks run normally. Raises ``GitError`` when there is nothing to commit or git rejects it.
    """
    if not is_repo(repo):
        raise GitError(f"not a git repository: {repo}")
    # No ":(exclude)" pathspec: git rejects it for a path that .gitignore lists.
    _git(repo, "add", "-A", "--", ".")
    # Unstage the ignored paths again, including ones the user staged earlier.
    for path in ignore:
        if any(_git(repo, "diff", "--cached", "--name-only", "-z", "--", path).split("\0")):
            _git(repo, "reset", "-q", "--", path)
    if not _git(repo, "diff", "--cached", "--name-only").strip():
        raise GitError(f"nothing to commit in {repo}")
    _git(repo, "commit", "-q", "-m", message)
    return head(repo)


def push(repo: Path, branch: str, remote: str = "origin") -> None:
    """``git push -u <remote> <branch>``."""
    _git(repo, "push", "-q", "-u", remote, branch)


def worktree_path_for(repo: Path, branch: str) -> Path:
    """``$XDG_STATE_HOME/baton/worktrees/<repo>-<hash>/<branch-slug>`` for ``repo``'s ``branch``."""
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    resolved = repo.resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:8]
    return base / "baton" / "worktrees" / f"{resolved.name}-{digest}" / branch_slug(branch)


def worktree_add(repo: Path, path: Path, branch: str, *, create: bool = False) -> None:
    """``git worktree add`` ``path`` on ``branch``; ``create`` branches it off the current HEAD."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if create:
        _git(repo, "worktree", "add", "-q", "-b", branch, str(path))
    else:
        _git(repo, "worktree", "add", "-q", str(path), branch)


def worktree_paths(repo: Path) -> list[Path]:
    """Paths of all worktrees registered for ``repo`` (including the main one)."""
    out = _git(repo, "worktree", "list", "--porcelain", "-z")
    return [Path(f[len("worktree ") :]) for f in out.split("\0") if f.startswith("worktree ")]


def fetch(repo: Path, remote: str = "origin") -> None:
    """``git fetch <remote>``."""
    _git(repo, "fetch", "-q", remote)


def ff_merge(repo: Path, ref: str) -> None:
    """Fast-forward the current branch to ``ref``; raises ``GitError`` if it has diverged."""
    _git(repo, "merge", "-q", "--ff-only", ref)


def worktree_remove(repo: Path, path: Path) -> None:
    """``git worktree remove`` without ``--force``: git refuses when the worktree has changes."""
    _git(repo, "worktree", "remove", str(path))


@contextmanager
def head_checkout(repo: Path) -> Iterator[Path]:
    """A temporary detached worktree of HEAD; removed on exit, also after errors."""
    tmp = Path(tempfile.mkdtemp(prefix="baton-head-"))
    path = tmp / "checkout"
    try:
        _git(repo, "worktree", "add", "-q", "--detach", str(path), "HEAD")
        yield path
    finally:
        with suppress(GitError):
            _git(repo, "worktree", "remove", "--force", str(path))
        shutil.rmtree(tmp, ignore_errors=True)
        with suppress(GitError):
            _git(repo, "worktree", "prune")
