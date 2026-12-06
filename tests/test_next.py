import io
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from baton.adapter import AgentResult
from baton.git import head, worktree_path_for
from baton.next import (
    EXIT_BASE_FAILING,
    EXIT_EXHAUSTED,
    EXIT_FAILED,
    EXIT_OK,
    EXIT_ROADMAP_PROBLEM,
    EXIT_STOPPED,
    EXIT_VERIFY_TIMEOUT,
    run_next,
    run_next_command,
)
from baton.plan import parse_plan

PLAN = """# Plan: Demo
Created: 2026-11-18 · Branch: main · Base: abc1234
Milestone: none

## Steps

### 1. {s1} feat: first
- **Why:** w
- **Verify:** `{verify}`

### 2. [ ] feat: second
- **Why:** w
- **Verify:** `true`

## Log
- 2026-11-18: created
"""


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True,
        capture_output=True,
    )


class FakeAdapter:
    def __init__(self, result: AgentResult | None = None, action=None) -> None:
        self.result = result or AgentResult(ok=True, text="done", cost=0.01)
        self.action = action
        self.prompts: list[str] = []

    def run(self, prompt: str, repo: Path, timeout: float) -> AgentResult:
        self.prompts.append(prompt)
        if self.action:
            self.action(repo)
        return self.result


def edit(repo: Path) -> None:
    (repo / "new.txt").write_text("hello\n")


def write_plan(repo: Path, s1: str = "[ ]", verify: str = "true") -> None:
    (repo / ".agent-plan.md").write_text(PLAN.format(s1=s1, verify=verify), encoding="utf-8")


def plan_of(repo: Path):
    return parse_plan((repo / ".agent-plan.md").read_text(encoding="utf-8"))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("")
    (tmp_path / "a.txt").write_text("a\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "init")
    write_plan(tmp_path)
    return tmp_path


def run(repo: Path, adapter: FakeAdapter, **kw) -> tuple[int, str]:
    out = io.StringIO()
    code = run_next(repo, adapter, out, today="2026-11-19", **kw)
    return code, out.getvalue()


def _plan_naming(repo: Path, *paths: str) -> None:
    text = (repo / ".agent-plan.md").read_text(encoding="utf-8")
    changes = ", ".join(f"`{p}`" for p in paths) + " and `uv run pytest`"
    old = "- **Verify:** `true`\n\n### 2."
    new = f"- **Changes:** {changes}\n{old}"
    (repo / ".agent-plan.md").write_text(text.replace(old, new, 1), encoding="utf-8")


def _ignore_local(repo: Path) -> None:
    (repo / ".gitignore").write_text("*.local\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "ignore")


def _make_ignored(r: Path) -> None:
    (r / "dot/.local/bin").mkdir(parents=True)
    (r / "dot/.local/bin/dot").write_text("x\n")


def test_ignored_file_named_in_changes_fails_before_commit(repo: Path) -> None:
    _ignore_local(repo)
    write_plan(repo, verify="true")
    _plan_naming(repo, "dot/.local/bin/dot")
    code, out = run(repo, FakeAdapter(action=_make_ignored))
    assert code == EXIT_FAILED
    assert "*.local" in out and "dot/.local/bin/dot" in out
    assert plan_of(repo).steps[0].status == "open"


def test_ignored_file_is_repaired_with_the_rule_in_the_prompt(repo, repair_chain) -> None:
    _, agents = repair_chain
    _ignore_local(repo)
    write_plan(repo, verify="true")
    _plan_naming(repo, "dot/.local/bin/dot")
    agents["first"].action = _make_ignored
    agents["second"].action = lambda r: (r / ".gitignore").write_text("")
    code, out = invoke_chain(repo, repair_chain, agent_name="first", tier="L")
    assert code == EXIT_OK, out
    assert "*.local" in agents["second"].prompts[0]


def test_tracked_missing_and_cache_paths_are_not_flagged(repo: Path) -> None:
    _ignore_local(repo)
    write_plan(repo, verify="true")
    _plan_naming(repo, "a.txt", "nowhere/missing.local", "src/baton/x.py")

    def act(r: Path) -> None:
        edit(r)
        (r / ".pytest_cache").mkdir()
        (r / ".pytest_cache/f").write_text("x")

    code, out = run(repo, FakeAdapter(action=act))
    assert code == EXIT_OK, out


def test_success_marks_pending_and_keeps_head(repo: Path) -> None:
    before = head(repo)
    adapter = FakeAdapter(action=edit)
    code, out = run(repo, adapter)
    assert code == EXIT_OK
    step = plan_of(repo).steps[0]
    assert step.status == "pending" and step.pending_on == before
    assert head(repo) == before
    assert "Step 1/2: feat: first" in out
    assert "new.txt" in out
    assert "git commit -m 'feat: first'" in out
    assert "feat: second" in out
    assert "step 1 implemented" in plan_of(repo).log[-1]
    assert "feat: first" in adapter.prompts[0] and "feat: second" not in adapter.prompts[0]


def test_verify_fails_keeps_step_open(repo: Path) -> None:
    write_plan(repo, verify="echo broken; exit 3")
    code, out = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_FAILED
    assert plan_of(repo).steps[0].status == "open"
    assert "broken" in out
    assert "verify failed (exit 3)" in plan_of(repo).log[-1]
    assert (repo / "new.txt").exists()


def test_agent_fails(repo: Path) -> None:
    adapter = FakeAdapter(AgentResult(ok=False, error="boom"))
    code, out = run(repo, adapter)
    assert code == EXIT_FAILED
    assert plan_of(repo).steps[0].status == "open"
    assert "boom" in out and "agent failed (boom)" in plan_of(repo).log[-1]


def test_agent_commits(repo: Path) -> None:
    def commit(r: Path) -> None:
        edit(r)
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "sneaky")

    before = head(repo)
    code, out = run(repo, FakeAdapter(action=commit))
    assert code == EXIT_FAILED
    assert plan_of(repo).steps[0].status == "open"
    assert "HEAD moved" in out and before in plan_of(repo).log[-1]


def test_no_verify_command_is_reported(repo: Path) -> None:
    write_plan(repo, verify="")
    code, out = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_OK
    assert "not verified" in out
    assert plan_of(repo).steps[0].status == "pending"


def test_gate_dirty_blocks(repo: Path) -> None:
    write_plan(repo, s1=f"[~] (on {head(repo)})")
    edit(repo)
    adapter = FakeAdapter()
    code, out = run(repo, adapter)
    assert code == EXIT_STOPPED
    assert adapter.prompts == []
    assert "new.txt" in out and "git commit -m 'feat: first'" in out


def test_command_checks_gate_before_resolving_agent(repo: Path) -> None:
    write_plan(repo, s1=f"[~] (on {head(repo)})")
    edit(repo)
    out = io.StringIO()
    code = run_next_command(repo, config_path=str(repo / "missing.toml"), out=out)
    assert code == EXIT_STOPPED
    assert "Step 1 is implemented but not committed" in out.getvalue()


def test_gate_committed_continues_with_next_step(repo: Path) -> None:
    write_plan(repo, s1=f"[~] (on {head(repo)})")
    (repo / "a.txt").write_text("changed\n")
    git(repo, "commit", "-q", "-am", "feat: first")
    done = head(repo)
    code, out = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_OK
    plan = plan_of(repo)
    assert plan.steps[0].status == "done" and plan.steps[0].commit == done
    assert plan.steps[1].status == "pending" and plan.steps[1].pending_on == done
    assert "Step 2/2: feat: second" in out


def test_gate_discarded_stops(repo: Path) -> None:
    write_plan(repo, s1=f"[~] (on {head(repo)})")
    adapter = FakeAdapter()
    code, out = run(repo, adapter)
    assert code == EXIT_STOPPED
    assert adapter.prompts == []
    assert "discarded" in out
    assert plan_of(repo).steps[0].status == "pending"


def test_dirty_tree_without_pending_step_refuses(repo: Path) -> None:
    edit(repo)
    adapter = FakeAdapter()
    code, out = run(repo, adapter)
    assert code == EXIT_STOPPED
    assert adapter.prompts == []
    assert "new.txt" in out


def test_no_open_step(repo: Path) -> None:
    text = (repo / ".agent-plan.md").read_text(encoding="utf-8")
    text = text.replace("[ ] feat: second", "[-] feat: second").replace(
        "[ ] feat: first", "[x] – abc1234 feat: first"
    )
    (repo / ".agent-plan.md").write_text(text, encoding="utf-8")
    code, out = run(repo, FakeAdapter())
    assert code == EXIT_STOPPED
    assert "No open steps" in out


def test_missing_plan(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    code, out = run(tmp_path, FakeAdapter())
    assert code == EXIT_STOPPED
    assert ".agent/plan.md" in out


@pytest.fixture(autouse=True)
def isolated_limit_state(monkeypatch, tmp_path_factory):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("limits-state")))


@pytest.fixture
def chain(repo, tmp_path_factory, monkeypatch):
    config = tmp_path_factory.mktemp("config") / "config.toml"
    config.write_text("""[agents.first]
adapter="claude"
command="first"
[agents.second]
adapter="codex"
command="second"
[agents.reviewer]
adapter="claude"
command="reviewer"
provider="independent"
[routes.review]
S=["reviewer"]
M=["reviewer"]
L=["reviewer"]
[routes.implement]
M=["first", "first", "second"]
""")
    agents = {
        "first": FakeAdapter(),
        "second": FakeAdapter(action=edit),
        "reviewer": FakeAdapter(AgentResult(ok=True, text='{"findings": []}')),
    }
    monkeypatch.setattr(
        "baton.routed.make_adapter", lambda agent, read_only=False: agents[agent.name]
    )
    return config, agents


@pytest.fixture
def routed_executions(monkeypatch):
    from baton.routed import RoutedAdapter

    executions = []

    def capture(*args, **kwargs):
        execution = RoutedAdapter(*args, **kwargs)
        if not kwargs.get("review"):
            executions.append(execution)
        return execution

    monkeypatch.setattr("baton.next.RoutedAdapter", capture)
    return executions


def invoke_chain(repo, chain, **kw):
    config, _ = chain
    out = io.StringIO()
    code = run_next_command(repo, config_path=str(config), out=out, **kw)
    return code, out.getvalue()


def test_limit_handoff_preserves_partial_work_and_verifies_once(repo, chain, routed_executions):
    from baton.limits import LimitStore, UsageLimit

    _, agents = chain
    write_plan(repo, verify="echo checked >> checks.txt; test -s new.txt")

    def partial(r):
        (r / "a.txt").write_text("staged partial\n")
        git(r, "add", "a.txt")
        (r / "a.txt").write_text("unstaged partial\n")
        (r / "scratch.txt").write_text("untracked partial\n")

    agents["first"] = FakeAdapter(AgentResult(ok=False, error="quota", limit=UsageLimit()), partial)
    before = head(repo)
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_OK
    assert len(agents["first"].prompts) == len(agents["second"].prompts) == 1
    prompt = agents["second"].prompts[0]
    for detail in ("staged partial", "unstaged partial", "scratch.txt", "feat: first", "Handoff"):
        assert detail in prompt
    assert "feat: second" not in prompt
    assert (repo / "scratch.txt").read_text() == "untracked partial\n"
    assert (repo / "checks.txt").read_text() == "checked\n"
    assert (repo / "a.txt").read_text() == "unstaged partial\n"
    assert head(repo) == before
    assert plan_of(repo).steps[0].pending_on == before
    assert sum("waiting for commit" in line for line in plan_of(repo).log) == 1
    assert "1h fallback" in out
    assert "first" in LimitStore().active()
    execution = routed_executions[0]
    assert execution.route.tier == "M"
    assert [agent.name for agent in execution.attempted_agents] == ["first", "second"]
    assert [agent.adapter for agent in execution.attempted_agents] == ["claude", "codex"]


@pytest.mark.parametrize("pinned", [False, True])
def test_limit_exhaustion_leaves_edits_and_step_open(repo, chain, pinned):
    from baton.limits import UsageLimit

    _, agents = chain
    for name in agents:
        agents[name] = FakeAdapter(AgentResult(ok=False, error="quota", limit=UsageLimit()), edit)
    code, out = invoke_chain(repo, chain, agent_name="first" if pinned else None)
    assert code == EXIT_EXHAUSTED
    assert plan_of(repo).steps[0].status == "open"
    assert (repo / "new.txt").read_text() == "hello\n"
    assert len(agents["first"].prompts) == 1
    assert len(agents["second"].prompts) == (0 if pinned else 1)
    assert "No available agents" in out and "preserve partial edits" in out


def test_resume_continues_open_step_from_partial_diff(repo, chain):
    _, agents = chain
    edit(repo)
    for name in ("first", "second"):
        agents[name] = FakeAdapter(action=lambda r: (r / "more.txt").write_text("more\n"))
    code, out = invoke_chain(repo, chain, resume=True)
    assert code == EXIT_OK, out
    prompt = agents["first"].prompts[0]
    assert "Handoff" in prompt and "new.txt" in prompt
    assert "Resuming from the partial diff" in out
    assert plan_of(repo).steps[0].status == "pending"


def test_resume_with_clean_tree_uses_plain_prompt(repo, chain):
    _, agents = chain
    agents["first"] = FakeAdapter(action=edit)
    code, _ = invoke_chain(repo, chain, resume=True)
    assert code == EXIT_OK
    assert "Handoff" not in agents["first"].prompts[0]


def test_dirty_open_step_is_refused_without_resume(repo, chain):
    _, agents = chain
    edit(repo)
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_STOPPED
    assert "no step is marked" in out
    assert not agents["first"].prompts


@pytest.mark.parametrize("limited", [False, True])
def test_moved_head_stops_before_successor_even_on_failure(repo, chain, limited):
    from baton.limits import LimitStore, UsageLimit

    _, agents = chain

    def commit(r):
        edit(r)
        git(r, "add", "-A")
        git(r, "commit", "-m", "unexpected")

    result = AgentResult(ok=False, error="quota", limit=UsageLimit() if limited else None)
    agents["first"] = FakeAdapter(result, commit)
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_FAILED
    assert "HEAD moved" in out
    assert not agents["second"].prompts
    assert not LimitStore().read()
    assert plan_of(repo).steps[0].status == "open"


def test_ordinary_failure_falls_back_to_next_agent_with_cooldown(repo, chain):
    from baton.limits import LimitStore
    from baton.routed import FAILURE_COOLDOWN

    _, agents = chain
    agents["first"] = FakeAdapter(AgentResult(ok=False, error="denied read_file"))
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_OK, out
    assert "denied read_file" in out and len(agents["second"].prompts) == 1
    assert "Handoff" in agents["second"].prompts[0]
    deadline = LimitStore().read()["first"]
    assert deadline - datetime.now(UTC) <= FAILURE_COOLDOWN


def test_all_agents_failing_is_a_plain_failure_not_exhaustion(repo, chain):
    _, agents = chain
    agents["first"] = FakeAdapter(AgentResult(ok=False, error="bad model"))
    agents["second"] = FakeAdapter(AgentResult(ok=False, error="no answer"))
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_FAILED and "no answer" in out
    assert plan_of(repo).steps[0].status == "open"


def test_cooldown_skips_agent_and_explicit_pin_does_not_fallback(repo, chain, routed_executions):
    from datetime import timedelta

    from baton.limits import LimitStore

    _, agents = chain
    LimitStore().set("first", datetime.now(UTC) + timedelta(hours=2))
    code, out = invoke_chain(repo, chain, agent_name="first")
    assert code == EXIT_EXHAUSTED and "Skipping first" in out
    assert not agents["first"].prompts and not agents["second"].prompts
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_OK and "Skipping first" in out
    assert not agents["first"].prompts and len(agents["second"].prompts) == 1
    assert routed_executions[0].attempted_agents == []
    assert [agent.name for agent in routed_executions[1].attempted_agents] == ["second"]


def test_provider_reset_time_is_persisted(repo, chain):
    from datetime import timedelta

    from baton.limits import LimitStore, UsageLimit

    _, agents = chain
    reset = datetime.now(UTC) + timedelta(hours=3)
    agents["first"] = FakeAdapter(AgentResult(ok=False, error="quota", limit=UsageLimit(reset)))
    assert invoke_chain(repo, chain)[0] == EXIT_OK
    assert LimitStore().read()["first"] == reset


def test_dry_run_selects_after_gate_and_skips_cooldown_without_writes(
    repo, chain, routed_executions
):
    from datetime import timedelta

    from baton.adapter import CodexAdapter
    from baton.limits import LimitStore

    _, agents = chain
    agents["second"] = CodexAdapter()
    write_plan(repo, s1=f"[~] (on {head(repo)})")
    (repo / "a.txt").write_text("previous step\n")
    git(repo, "commit", "-am", "previous")
    LimitStore().set("first", datetime.now(UTC) + timedelta(hours=2))
    plan_before = (repo / ".agent-plan.md").read_bytes()
    state_before = LimitStore().path.read_bytes()
    code, out = invoke_chain(repo, chain, dry_run=True)
    assert code == EXIT_OK
    assert "Step 2/2" in out and "agent second (codex)" in out
    assert not agents["first"].prompts
    assert (repo / ".agent-plan.md").read_bytes() == plan_before
    assert LimitStore().path.read_bytes() == state_before
    assert not (repo / "new.txt").exists()
    assert routed_executions[0].attempted_agents == []


def test_cli_limit_recovery(repo, chain, monkeypatch, capsys, routed_executions):
    import json
    import sys

    from baton.adapter import make_adapter
    from baton.cli import main
    from baton.limits import LimitStore

    config, _ = chain
    first = config.parent / "first"
    second = config.parent / "second"
    reviewer = config.parent / "reviewer"
    reviewer.write_text(
        f"#!{sys.executable}\nimport json\n"
        "print(json.dumps({'is_error': False, 'result': '{\"findings\": []}'}))\n"
    )
    reviewer.chmod(0o755)
    first.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\nfrom pathlib import Path\n"
        "if '--version' in sys.argv:\n    print('fake 1.0'); sys.exit(0)\n"
        "if 'plan' in sys.argv:\n"
        "    print(json.dumps({'is_error': False, 'result': 'OK'})); sys.exit(0)\n"
        "Path('a.txt').write_text('partial implementation\\n')\n"
        "Path('notes.txt').write_text('partial notes\\n')\n"
        "print(json.dumps({'is_error': True, 'result': 'Usage limit reached'}))\n"
    )
    second.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\nfrom pathlib import Path\n"
        "prompt = sys.stdin.read()\n"
        "assert 'partial implementation' in prompt and 'notes.txt' in prompt\n"
        "assert Path('notes.txt').read_text() == 'partial notes\\n'\n"
        "Path('a.txt').write_text('finished implementation\\n')\n"
        "print(json.dumps({'type': 'item.completed', 'item': "
        "{'type': 'agent_message', 'text': 'done'}}))\n"
        "print(json.dumps({'type': 'turn.completed'}))\n"
    )
    first.chmod(0o755)
    second.chmod(0o755)
    config.write_text(
        config.read_text()
        .replace('command="first"', f"command={json.dumps(str(first))}")
        .replace('command="second"', f"command={json.dumps(str(second))}")
        .replace('command="reviewer"', f"command={json.dumps(str(reviewer))}")
    )
    monkeypatch.setattr("baton.routed.make_adapter", make_adapter)
    before = head(repo)
    args = ["--config", str(config)]
    assert main([*args, "next", "--path", str(repo)]) == EXIT_OK
    assert "1h fallback" in capsys.readouterr().out
    assert (repo / "a.txt").read_text() == "finished implementation\n"
    assert head(repo) == before
    assert plan_of(repo).steps[0].status == "pending"
    assert "first" in LimitStore().active()
    execution = routed_executions[0]
    assert execution.route.tier == "M"
    assert [agent.name for agent in execution.attempted_agents] == ["first", "second"]
    assert [agent.adapter for agent in execution.attempted_agents] == ["claude", "codex"]
    assert main([*args, "status", "--path", str(repo)]) == EXIT_OK
    assert "first: cooldown until" in capsys.readouterr().out
    assert main([*args, "recheck", "first"]) == EXIT_OK
    assert "probe succeeded" in capsys.readouterr().out
    assert "first" not in LimitStore().active()
    assert main([*args, "status", "--path", str(repo)]) == EXIT_OK
    assert "first: available" in capsys.readouterr().out
    assert (repo / "notes.txt").read_text() == "partial notes\n"
    assert head(repo) == before


def test_dry_run_without_state_creates_no_files(repo, chain, monkeypatch, tmp_path_factory):
    from baton.adapter import ClaudeAdapter
    from baton.limits import LimitStore

    state = tmp_path_factory.mktemp("empty-state") / "not-created"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    _, agents = chain
    agents["first"] = ClaudeAdapter()
    before = (repo / ".agent-plan.md").read_bytes()
    assert invoke_chain(repo, chain, dry_run=True)[0] == EXIT_OK
    assert not state.exists()
    assert not LimitStore().read()
    assert (repo / ".agent-plan.md").read_bytes() == before


def test_malformed_state_stops_before_agent(repo, chain):
    from baton.limits import LimitStore

    store = LimitStore()
    store.path.parent.mkdir(parents=True)
    store.path.write_text("broken")
    _, agents = chain
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_FAILED and "Repair or move" in out
    assert not agents["first"].prompts and not agents["second"].prompts
    assert store.path.read_text() == "broken"


@pytest.mark.parametrize(
    ("size", "tier", "agent_name", "expected_tier", "expected_agent"),
    [
        (None, None, None, "M", "first"),
        ("S", None, None, "S", "first"),
        ("S", "L", None, "L", "first"),
        ("L", None, "second", "L", "second"),
        ("L", "S", "second", "S", "second"),
    ],
)
def test_execution_retains_effective_route(
    repo, chain, routed_executions, size, tier, agent_name, expected_tier, expected_agent
):
    config, _ = chain
    with config.open("a") as stream:
        stream.write('S=["first", "second"]\nL=["first", "second"]\n')
    if size:
        plan = repo / ".agent-plan.md"
        plan.write_text(plan.read_text().replace("- **Why:** w", f"- **Size:** {size}"))
    assert invoke_chain(repo, chain, tier=tier, agent_name=agent_name)[0] == EXIT_OK
    execution = routed_executions[0]
    assert execution.route.tier == expected_tier
    assert [agent.name for agent in execution.attempted_agents] == [expected_agent]
    if agent_name:
        assert [agent.name for agent in execution.route.agents] == [agent_name]


@pytest.fixture
def repair_chain(repo, chain):
    config, agents = chain
    with config.open("a") as stream:
        stream.write('\n[routes.fix]\nM=["second"]\nL=["second"]\n')
    write_plan(repo, verify="echo repair-needed; test -s new.txt")
    return config, agents


def test_failed_verify_is_repaired_in_same_tree(repo, repair_chain, routed_executions):
    _, agents = repair_chain
    agents["first"].action = lambda r: (r / "partial.txt").write_text("keep me")
    before = head(repo)
    code, out = invoke_chain(repo, repair_chain, agent_name="first", tier="L")
    assert code == EXIT_OK
    assert "Attempting same-tier repair" in out
    prompt = agents["second"].prompts[0]
    assert "repair-needed" in prompt and "Outcome: exit 1" in prompt
    assert "feat: first" in prompt and "feat: second" not in prompt
    assert (repo / "partial.txt").read_text() == "keep me"
    assert (repo / "new.txt").exists()
    assert plan_of(repo).steps[0].status == "pending"
    assert head(repo) == before
    assert [e.route.tier for e in routed_executions] == ["L", "L"]
    assert [a.name for a in routed_executions[0].attempted_agents] == ["first", "second"]
    assert "Agent cost: $0.0200" in out


@pytest.mark.parametrize("mode", ["failed", "committed", "ineffective", "cooldown", "quota"])
def test_unsuccessful_fix_leaves_step_open(repo, repair_chain, mode):
    from datetime import timedelta

    from baton.limits import LimitStore, UsageLimit

    _, agents = repair_chain
    agents["first"].action = lambda r: (r / "partial.txt").write_text("keep me")
    if mode == "failed":
        agents["second"] = FakeAdapter(AgentResult(ok=False, error="fix failed"))
    elif mode == "committed":

        def commit(r):
            edit(r)
            git(r, "add", "-A")
            git(r, "commit", "-m", "unwanted fix commit")

        agents["second"].action = commit
    elif mode == "ineffective":
        agents["second"].action = None
    elif mode == "cooldown":
        LimitStore().set("second", datetime.now(UTC) + timedelta(hours=2))
    else:
        agents["second"] = FakeAdapter(AgentResult(ok=False, error="quota", limit=UsageLimit()))
    code, out = invoke_chain(repo, repair_chain)
    assert code == EXIT_FAILED
    assert plan_of(repo).steps[0].status == "open"
    assert (repo / "partial.txt").read_text() == "keep me"
    if mode == "committed":
        assert "HEAD moved" in out
    elif mode == "ineffective":
        assert "Verify failed" in out and "repair-needed" in out
    else:
        assert "fix agent failed" in out


@pytest.mark.parametrize("verify", ["true", ""])
def test_passing_or_absent_verify_does_not_resolve_fix(repo, chain, verify):
    # No fix route exists: resolution must remain lazy.
    write_plan(repo, verify=verify)
    assert invoke_chain(repo, chain)[0] == EXIT_OK
    assert not chain[1]["second"].prompts


def test_failed_verify_diagnoses_missing_fix_route(repo, chain):
    write_plan(repo, verify="false")
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_FAILED and "missing route" in out and "[routes.fix] M" in out
    assert plan_of(repo).steps[0].status == "open"


def test_legacy_config_does_not_require_fix_route(repo, chain):
    config, agents = chain
    config.write_text('[agents.first]\nadapter="claude"\ncommand="first"\n')
    write_plan(repo, verify="false")
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_FAILED and "Verify failed" in out
    assert len(agents["first"].prompts) == 1
    assert "missing route" not in out


def test_fix_quota_handoff_keeps_all_participants(repo, repair_chain, routed_executions):
    from baton.limits import UsageLimit

    config, agents = repair_chain
    config.write_text(
        config.read_text()
        .replace(
            "[routes.fix]",
            '[agents.third]\nadapter="pi"\ncommand="third"\nprovider="google"\n[routes.fix]',
        )
        .replace('M=["second"]', 'M=["second", "third"]')
    )
    agents["second"] = FakeAdapter(AgentResult(ok=False, error="quota", limit=UsageLimit()))
    agents["third"] = FakeAdapter(action=edit)
    assert invoke_chain(repo, repair_chain)[0] == EXIT_OK
    assert [a.name for a in routed_executions[0].attempted_agents] == ["first", "second", "third"]
    assert "Handoff" in agents["third"].prompts[0]
    assert "repair-needed" in agents["third"].prompts[0]


def test_timed_out_verify_stops_without_starting_a_fix_agent(repo, repair_chain, monkeypatch):
    from baton.verify import VerifyResult

    calls = []

    def verify(command, cwd, timeout):
        calls.append(command)
        return VerifyResult(True, False, None, True, "test hung", command)

    monkeypatch.setattr("baton.next.run_verify", verify)
    before = head(repo)
    code, out = invoke_chain(repo, repair_chain, verify_timeout=3)
    assert code == EXIT_VERIFY_TIMEOUT
    assert len(calls) == 1
    assert repair_chain[1]["second"].prompts == []
    assert "Verify timed out after 3s" in out and "--verify-timeout" in out
    assert head(repo) == before
    assert "[ ]" in (repo / ".agent-plan.md").read_text()
    assert "verify timed out" in (repo / ".agent-plan.md").read_text()


@pytest.mark.parametrize("tier", ["S", "M", "L"])
@pytest.mark.parametrize("succeeds", [False, True])
def test_verification_escalates_once_then_stops(
    repo, repair_chain, routed_executions, monkeypatch, tier, succeeds
):
    config, agents = repair_chain
    config.write_text(
        config.read_text()
        .replace(
            "[routes.implement]",
            '[agents.strong]\nadapter="pi"\ncommand="strong"\nprovider="google"\n[routes.implement]',
        )
        .replace('L=["second"]', 'L=["strong"]\nS=["second"]')
    )
    events = []
    agents["first"].action = lambda r: events.append("implement")
    agents["second"].action = lambda r: events.append("same-tier fix")

    def strong(r):
        events.append("L fix")
        if succeeds and (tier != "L" or len(agents["strong"].prompts) == 2):
            edit(r)

    agents["strong"] = FakeAdapter(action=strong)
    from baton.verify import run_verify

    def verify(command, cwd, timeout):
        events.append("verify")
        return run_verify(command, cwd, timeout)

    monkeypatch.setattr("baton.next.run_verify", verify)
    # Changing diagnostic output makes it observable which failure the fixer receives.
    write_plan(
        repo,
        verify=(
            "echo failure-$(test -f checked && echo second || echo first); "
            "touch checked; test -s new.txt"
        ),
    )
    before = head(repo)
    code, out = invoke_chain(repo, repair_chain, agent_name="first", tier=tier)
    assert code == (EXIT_OK if succeeds else EXIT_FAILED)
    assert events == [
        "implement",
        "verify",
        "L fix" if tier == "L" else "same-tier fix",
        "verify",
        "L fix",
        "verify",
    ]
    assert [e.route.tier for e in routed_executions] == [tier, tier, "L"]
    assert "failure-second" in agents["strong"].prompts[-1]
    if tier == "L":
        assert len(agents["strong"].prompts) == 2
    else:
        assert "failure-first" in agents["second"].prompts[0]
    assert out.index("Attempting same-tier repair") < out.index("Escalating repair to tier L")
    assert head(repo) == before
    assert (repo / "checked").exists()
    assert plan_of(repo).steps[0].status == ("pending" if succeeds else "open")
    assert "after 2 repair attempts" in plan_of(repo).log[-1]
    if not succeeds:
        assert "failure-second" in out and "step stays open" in out


@pytest.mark.parametrize("mode", ["missing", "cooldown", "quota", "failed", "committed"])
def test_escalation_route_failure_stops_with_partial_work(repo, repair_chain, mode):
    from datetime import timedelta

    from baton.limits import LimitStore, UsageLimit

    config, agents = repair_chain
    config.write_text(
        config.read_text()
        .replace(
            "[routes.fix]",
            '[agents.strong]\nadapter="pi"\ncommand="strong"\nprovider="google"\n[routes.fix]',
        )
        .replace('L=["second"]', "" if mode == "missing" else 'L=["strong"]')
    )
    agents["second"].action = lambda r: (r / "partial-fix").write_text("preserved")
    agents["strong"] = FakeAdapter(AgentResult(ok=False, error="broken"))
    if mode == "cooldown":
        LimitStore().set("strong", datetime.now(UTC) + timedelta(hours=2))
    elif mode == "quota":
        agents["strong"].result = AgentResult(ok=False, error="quota", limit=UsageLimit())
    elif mode == "committed":

        def commit(r):
            git(r, "add", "-A")
            git(r, "commit", "-m", "unexpected L commit")

        agents["strong"].action = commit
    code, out = invoke_chain(repo, repair_chain)
    assert code == EXIT_FAILED
    assert plan_of(repo).steps[0].status == "open"
    assert (repo / "partial-fix").read_text() == "preserved"
    assert len(agents["second"].prompts) == 1
    if mode == "missing":
        assert "[routes.fix] L" in out
    elif mode == "committed":
        assert "HEAD moved" in out
    else:
        assert "fix agent failed" in out


def test_escalation_handoff_keeps_retry_budget_and_participants(
    repo, repair_chain, routed_executions
):
    from baton.limits import UsageLimit

    config, agents = repair_chain
    config.write_text(
        config.read_text()
        .replace(
            "[routes.fix]",
            '[agents.limited]\nadapter="claude"\ncommand="limited"\n'
            '[agents.final]\nadapter="pi"\ncommand="final"\nprovider="google"\n[routes.fix]',
        )
        .replace('L=["second"]', 'L=["limited", "final"]')
    )
    agents["second"].action = None
    agents["limited"] = FakeAdapter(
        AgentResult(ok=False, error="quota", limit=UsageLimit()),
        lambda r: (r / "partial-L").write_text("preserve L work"),
    )

    def finish(r):
        assert (r / "partial-L").read_text() == "preserve L work"
        edit(r)

    agents["final"] = FakeAdapter(action=finish)
    write_plan(repo, verify="echo checked >> checks; echo latest-failure; test -s new.txt")
    code, out = invoke_chain(repo, repair_chain)
    assert code == EXIT_OK
    assert (repo / "checks").read_text().splitlines() == ["checked"] * 3
    assert [a.name for a in routed_executions[0].attempted_agents] == [
        "first",
        "second",
        "limited",
        "final",
    ]
    prompt = agents["final"].prompts[0]
    assert "Handoff" in prompt and "latest-failure" in prompt and "partial-L" in prompt
    assert out.count("Escalating repair to tier L") == 1
    assert plan_of(repo).steps[0].status == "pending"


@pytest.mark.parametrize("verify", ["true", ""])
@pytest.mark.parametrize("critical", [False, True])
def test_cli_reports_independent_review_before_commit(repo, chain, capsys, verify, critical):
    import json

    from baton.cli import main

    config, agents = chain
    write_plan(repo, verify=verify)
    agents["first"].action = edit
    findings = (
        [
            {"severity": "informational", "message": "context"},
            {"severity": "warning", "message": "missing edge test"},
            {"severity": "critical", "message": "data loss", "path": "new.txt", "line": 1},
        ]
        if critical
        else []
    )
    agents["reviewer"].result = AgentResult(ok=True, text=json.dumps({"findings": findings}))
    locations = []

    def inspect(cwd):
        locations.append(cwd)
        assert cwd != repo and not (cwd / ".git").exists()
        assert not (cwd / "new.txt").exists()
        (cwd / "reviewer-scratch").write_text("disposable")

    agents["reviewer"].action = inspect
    before = head(repo)
    assert main(["--config", str(config), "next", "--path", str(repo)]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Independent reviewer: reviewer (claude)" in out
    assert out.index("Checks:") < out.index("Independent reviewer:") < out.index("Commit:")
    if critical:
        assert out.index("CRITICAL:") < out.index("WARNING:") < out.index("INFORMATIONAL:")
        assert "new.txt:1: data loss" in out
    else:
        assert "No findings." in out
    if not verify:
        assert "not verified" in out
    assert "review reviewer: critical=" in plan_of(repo).log[-1]
    assert plan_of(repo).steps[0].status == "pending"
    assert head(repo) == before
    assert not locations[0].exists()
    assert not (repo / "reviewer-scratch").exists()
    assert "hello" in agents["reviewer"].prompts[0]


@pytest.mark.parametrize(
    "mode",
    [
        "malformed",
        "failed",
        "quota",
        "cooldown",
        "missing",
        "same-provider",
        "unknown-author",
        "stale",
    ],
)
def test_review_failure_leaves_candidate_open(repo, chain, mode):
    from datetime import timedelta

    from baton.limits import LimitStore, UsageLimit

    config, agents = chain
    agents["first"].action = edit
    if mode == "malformed":
        agents["reviewer"].result = AgentResult(ok=True, text="looks good")
    elif mode == "failed":
        agents["reviewer"].result = AgentResult(ok=False, error="review crashed")
    elif mode == "quota":
        agents["reviewer"].result = AgentResult(ok=False, error="quota", limit=UsageLimit())
    elif mode == "cooldown":
        LimitStore().set("reviewer", datetime.now(UTC) + timedelta(hours=1))
    elif mode == "missing":
        config.write_text(config.read_text().replace("[routes.review]", "[routes.fix]"))
    elif mode == "same-provider":
        config.write_text(
            config.read_text().replace('provider="independent"', 'provider="anthropic"')
        )
    elif mode == "unknown-author":
        config.write_text(
            config.read_text().replace(
                'adapter="claude"\ncommand="first"', 'adapter="pi"\ncommand="first"'
            )
        )
    else:
        agents["reviewer"].action = lambda cwd: (repo / "new.txt").write_text(
            "changed during review"
        )
    before = head(repo)
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_FAILED
    assert "Independent review failed" in out and "step stays open" in out
    assert "Commit:" not in out
    assert "independent review failed" in plan_of(repo).log[-1]
    assert plan_of(repo).steps[0].status == "open"
    assert (repo / "new.txt").exists() and head(repo) == before
    if mode == "quota":
        assert "reviewer" in LimitStore().active()


def test_reviewer_quota_uses_next_independent_reviewer_in_fresh_directory(repo, chain):
    from baton.limits import LimitStore, UsageLimit

    config, agents = chain
    config.write_text(
        config.read_text()
        .replace(
            "[routes.review]",
            '[agents.backup]\nadapter="pi"\ncommand="backup"\nprovider="another"\n[routes.review]',
        )
        .replace('M=["reviewer"]', 'M=["reviewer", "reviewer", "backup"]')
    )
    agents["first"].action = edit
    locations = []
    agents["reviewer"].result = AgentResult(ok=False, error="quota", limit=UsageLimit())
    agents["reviewer"].action = lambda cwd: locations.append(cwd)
    agents["backup"] = FakeAdapter(AgentResult(ok=True, text='{"findings": []}'))
    agents["backup"].action = lambda cwd: locations.append(cwd)
    code, out = invoke_chain(repo, chain)
    assert code == EXIT_OK
    assert "Independent reviewer: backup" in out
    assert len(agents["reviewer"].prompts) == len(agents["backup"].prompts) == 1
    assert locations[0] != locations[1] and all(not p.exists() for p in locations)
    assert agents["reviewer"].prompts == agents["backup"].prompts
    assert "reviewer" in LimitStore().active()


def test_review_excludes_partial_implementer_and_fixer_providers(repo, repair_chain):
    from baton.limits import UsageLimit

    config, agents = repair_chain
    config.write_text(
        config.read_text()
        .replace('M=["first", "first", "second"]', 'M=["first", "second"]')
        .replace('M=["reviewer"]', 'M=["first", "second", "reviewer"]')
    )
    agents["first"] = FakeAdapter(AgentResult(ok=False, error="quota", limit=UsageLimit()))
    agents["second"].action = None

    # The second author implements and then repairs; both providers remain excluded.
    def repair_after_implementation(cwd):
        if len(agents["second"].prompts) == 2:
            edit(cwd)

    agents["second"].action = repair_after_implementation
    assert invoke_chain(repo, repair_chain)[0] == EXIT_OK
    assert len(agents["first"].prompts) == 1
    assert len(agents["second"].prompts) == 2
    assert len(agents["reviewer"].prompts) == 1


def test_dry_run_does_not_start_review_or_require_its_route(repo, chain):
    from baton.adapter import ClaudeAdapter

    config, agents = chain
    config.write_text(config.read_text().replace("[routes.review]", "[routes.fix]"))
    agents["first"] = ClaudeAdapter()
    assert invoke_chain(repo, chain, dry_run=True)[0] == EXIT_OK
    assert not agents["reviewer"].prompts


def test_cli_quality_loop_with_partial_handoff_and_independent_review(
    repo, tmp_path_factory, capsys
):
    import json
    import sys

    from baton.cli import main
    from baton.limits import LimitStore

    support = tmp_path_factory.mktemp("quality-loop")
    executables = support / "executables"
    executables.mkdir()
    events = support / "events"

    def executable(name, action, response):
        path = executables / name
        path.write_text(
            f"#!{sys.executable}\nimport json, sys\nfrom pathlib import Path\n"
            f'with Path({str(events)!r}).open("a") as log: log.write({name!r} + "\\n")\n'
            "prompt = sys.stdin.read()\n" + action + "\n" + f"print(json.dumps({response!r}))\n"
        )
        path.chmod(0o755)
        return str(path)

    commands = {}
    commands["limited"] = executable(
        "limited",
        "Path('a.txt').write_text('partial implementation\\n')\n"
        "Path('notes.txt').write_text('preserved partial notes\\n')",
        {"is_error": True, "result": "Usage limit reached"},
    )
    commands["implementer"] = executable(
        "implementer",
        "assert 'partial implementation' in prompt and 'notes.txt' in prompt\n"
        "assert Path('notes.txt').read_text() == 'preserved partial notes\\n'\n"
        "Path('a.txt').write_text('implemented but broken\\n')",
        {"is_error": False, "result": "implemented"},
    )
    commands["fixer"] = executable(
        "fixer",
        "assert 'Outcome: exit 1' in prompt and 'quality-failure' in prompt\n"
        "Path('a.txt').write_text('first repair still broken\\n')",
        {"is_error": False, "result": "first fix"},
    )
    commands["strong"] = executable(
        "strong",
        "assert 'Outcome: exit 1' in prompt and 'quality-failure' in prompt\n"
        "assert Path('a.txt').read_text() == 'first repair still broken\\n'\n"
        "Path('a.txt').write_text('correct\\n')\n"
        "Path('new.txt').write_text('new implementation content\\n')",
        {"is_error": False, "result": "L fix"},
    )
    commands["reviewer"] = executable(
        "reviewer",
        f"assert Path.cwd() != Path({str(repo)!r})\n"
        "assert not Path('a.txt').exists()\n"
        "assert 'new implementation content' in prompt and 'preserved partial notes' in prompt\n"
        "assert 'correct' in prompt\nPath('scratch').write_text('temporary reviewer edit')",
        {"is_error": False, "result": '{"findings": []}'},
    )
    providers = {
        "limited": "anthropic",
        "implementer": "openai",
        "fixer": "anthropic",
        "strong": "openai",
        "reviewer": "google",
    }
    config = support / "quality.toml"
    config.write_text(
        "\n".join(
            f'[agents.{name}]\nadapter="claude"\ncommand={json.dumps(command)}\n'
            f"provider={json.dumps(providers[name])}\n"
            for name, command in commands.items()
        )
        + """
[routes.implement]
M=["limited", "implementer"]
[routes.fix]
M=["fixer"]
L=["strong"]
[routes.review]
M=["limited", "fixer", "implementer", "strong", "reviewer"]
"""
    )
    write_plan(repo, verify="echo checked >> checks; echo quality-failure; grep -qx correct a.txt")
    before = head(repo)
    assert main(["--config", str(config), "next", "--path", str(repo)]) == EXIT_OK
    out = capsys.readouterr().out
    assert events.read_text().splitlines() == [
        "limited",
        "implementer",
        "fixer",
        "strong",
        "reviewer",
    ]
    assert (repo / "checks").read_text().splitlines() == ["checked"] * 3
    assert (repo / "notes.txt").read_text() == "preserved partial notes\n"
    assert (repo / "new.txt").read_text() == "new implementation content\n"
    assert not (repo / "scratch").exists()
    assert "limited" in LimitStore().active()
    assert out.index("same-tier repair") < out.index("Escalating repair to tier L")
    assert "Independent reviewer: reviewer" in out and "No findings." in out
    assert plan_of(repo).steps[0].status == "pending"
    assert "after 2 repair attempts; review reviewer: critical=0" in plan_of(repo).log[-1]
    assert head(repo) == before


@pytest.fixture
def git_identity(monkeypatch):
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.com")


def _log_subjects(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "log", "--format=%s"], check=True, capture_output=True, text=True
    )
    return out.stdout.splitlines()


def test_commit_flag_commits_with_step_message(repo, git_identity) -> None:
    before = head(repo)
    code, out = run(repo, FakeAdapter(action=edit), commit=True)
    assert code == EXIT_OK
    assert head(repo) != before
    assert _log_subjects(repo)[:2] == ["feat: first", "init"]
    step = plan_of(repo).steps[0]
    assert step.status == "done" and step.commit == head(repo)
    assert f"Committed: {head(repo)} feat: first" in out
    assert "git commit" not in out
    assert "run `baton next` for step 2" in out
    tracked = subprocess.run(
        ["git", "-C", str(repo), "ls-files"], check=True, capture_output=True, text=True
    ).stdout.split()
    assert "new.txt" in tracked and ".agent-plan.md" not in tracked
    assert "committed (" in plan_of(repo).log[-1]


def test_commit_flag_without_verify_command(repo, git_identity) -> None:
    write_plan(repo, verify="")
    code, out = run(repo, FakeAdapter(action=edit), commit=True)
    assert code == EXIT_FAILED and "require a Verify command" in out
    assert plan_of(repo).steps[0].status == "open"


def test_without_commit_flag_behaviour_is_unchanged(repo, git_identity) -> None:
    before = head(repo)
    code, out = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_OK and head(repo) == before
    assert plan_of(repo).steps[0].status == "pending"
    assert "git commit -m" in out


def test_failed_verify_does_not_commit(repo, git_identity) -> None:
    write_plan(repo, verify="false")
    before = head(repo)
    code, _ = run(repo, FakeAdapter(action=edit), commit=True)
    assert code == EXIT_FAILED and head(repo) == before
    assert plan_of(repo).steps[0].status == "open"


def test_critical_finding_blocks_auto_commit(repo, chain, git_identity, capsys) -> None:
    import json

    from baton.cli import main

    config, agents = chain
    agents["first"].action = edit
    findings = [{"severity": "critical", "message": "data loss"}]
    agents["reviewer"].result = AgentResult(ok=True, text=json.dumps({"findings": findings}))
    before = head(repo)
    argv = ["--config", str(config), "next", "--path", str(repo), "--commit"]
    assert main(argv) == EXIT_FAILED
    out = capsys.readouterr().out
    assert "blocked by critical review findings" in out
    assert head(repo) == before
    assert plan_of(repo).steps[0].status == "pending"
    assert "auto-commit: critical review findings" in plan_of(repo).log[-1]


def test_warning_finding_does_not_block_auto_commit(repo, chain, git_identity, capsys) -> None:
    import json

    from baton.cli import main

    config, agents = chain
    agents["first"].action = edit
    findings = [{"severity": "warning", "message": "edge case"}]
    agents["reviewer"].result = AgentResult(ok=True, text=json.dumps({"findings": findings}))
    argv = ["--config", str(config), "next", "--path", str(repo), "--commit"]
    assert main(argv) == EXIT_OK
    assert "WARNING:" in capsys.readouterr().out
    assert plan_of(repo).steps[0].status == "done"
    assert _log_subjects(repo)[0] == "feat: first"


def test_failing_pre_commit_hook_leaves_step_pending(repo, git_identity) -> None:
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho nope >&2\nexit 1\n")
    hook.chmod(0o755)
    before = head(repo)
    code, out = run(repo, FakeAdapter(action=edit), commit=True)
    assert code == EXIT_FAILED and head(repo) == before
    assert "Auto-commit failed" in out and "nope" in out
    step = plan_of(repo).steps[0]
    assert step.status == "pending" and step.pending_on == before
    assert "auto-commit: commit failed" in plan_of(repo).log[-1]


def test_commit_flag_second_run_continues_after_auto_commit(repo, git_identity) -> None:
    run(repo, FakeAdapter(action=edit), commit=True)
    code, out = run(
        repo, FakeAdapter(action=lambda r: (r / "b.txt").write_text("b\n")), commit=True
    )
    assert code == EXIT_OK and "Step 2/2" in out
    assert _log_subjects(repo)[:2] == ["feat: second", "feat: first"]
    assert [s.status for s in plan_of(repo).steps] == ["done", "done"]


def _files_of(repo: Path, rev: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "show", "--name-only", "--format=", rev],
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.split()


def test_roadmap_changes_only_in_first_and_last_commit(repo, git_identity) -> None:
    (repo / ".git" / "info" / "exclude").write_text(".agent-plan.md\n")
    (repo / "docs").mkdir()
    roadmap = repo / "docs" / "ROADMAP.md"
    roadmap.write_text("# Roadmap: Demo\n\n## Milestones\n\n### M1 [ ] First\n- **Goal:** g\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "roadmap")
    plan = (repo / ".agent-plan.md").read_text()
    tracked = "Milestone: M1 – First (docs/ROADMAP.md, tracked)"
    (repo / ".agent-plan.md").write_text(plan.replace("Milestone: none", tracked))

    code, out = run(repo, FakeAdapter(action=edit), commit=True)
    assert code == EXIT_OK, out
    assert "docs/ROADMAP.md" in _files_of(repo, "HEAD")
    assert "### M1 [~] First" in roadmap.read_text()

    code, _ = run(repo, FakeAdapter(action=lambda r: (r / "b.txt").write_text("b\n")), commit=True)
    assert code == EXIT_OK
    assert "docs/ROADMAP.md" in _files_of(repo, "HEAD")
    assert "### M1 [x] First" in roadmap.read_text()
    assert "M1 done (Demo)" in roadmap.read_text()
    dirty = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True
    ).stdout
    assert dirty == ""


def test_missing_tracked_roadmap_blocks_commit(repo, git_identity) -> None:
    plan = (repo / ".agent-plan.md").read_text()
    tracked = "Milestone: M1 – First (docs/ROADMAP.md, tracked)"
    (repo / ".agent-plan.md").write_text(plan.replace("Milestone: none", tracked))
    before = head(repo)
    code, out = run(repo, FakeAdapter(action=edit), commit=True)
    assert code == EXIT_FAILED and head(repo) == before
    assert "roadmap docs/ROADMAP.md not found" in out
    assert plan_of(repo).steps[0].status == "open"


def _branch(repo: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "branch", "--show-current"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit_count(repo: Path, ref: str) -> int:
    return int(
        subprocess.run(
            ["git", "-C", str(repo), "rev-list", "--count", ref],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )


def test_commit_creates_milestone_branch_and_leaves_base_untouched(repo, git_identity) -> None:
    base = _branch(repo)
    base_head = head(repo)
    code, out = run(repo, FakeAdapter(action=edit), commit=True)
    assert code == EXIT_OK
    assert _branch(repo) == "baton/demo"
    assert f"Branch: baton/demo (created from {base_head})" in out
    code, out = run(
        repo, FakeAdapter(action=lambda r: (r / "b.txt").write_text("b\n")), commit=True
    )
    assert code == EXIT_OK and "Branch: baton/demo\n" in out
    assert _commit_count(repo, "baton/demo") == _commit_count(repo, base) + 2
    base_now = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short", base], capture_output=True, text=True
    ).stdout.strip()
    assert base_now == base_head


def test_commit_switches_to_existing_milestone_branch(repo, git_identity) -> None:
    base = _branch(repo)
    git(repo, "branch", "baton/demo")
    code, out = run(repo, FakeAdapter(action=edit), commit=True)
    assert code == EXIT_OK and "Branch: baton/demo (switched to)" in out
    assert _branch(repo) == "baton/demo" and _commit_count(repo, base) == 1


def test_dirty_tree_never_leads_to_a_branch_switch(repo, git_identity) -> None:
    base = _branch(repo)
    (repo / "wip.txt").write_text("wip\n")
    adapter = FakeAdapter(action=edit)
    code, _ = run(repo, adapter, commit=True)
    assert code == EXIT_STOPPED and _branch(repo) == base and not adapter.prompts


def test_enter_branch_refuses_dirty_tree(repo) -> None:
    from baton.next import _enter_branch

    (repo / "wip.txt").write_text("wip\n")
    base = _branch(repo)
    out = io.StringIO()
    assert _enter_branch(repo, plan_of(repo), out) is False
    assert "wip.txt" in out.getvalue() and "Cannot switch to baton/demo" in out.getvalue()
    assert _branch(repo) == base


def test_dirty_tree_is_fine_when_already_on_milestone_branch(repo, git_identity) -> None:
    git(repo, "switch", "-c", "baton/demo")
    code, _ = run(repo, FakeAdapter(action=edit), commit=True)
    assert code == EXIT_OK and _branch(repo) == "baton/demo"


def test_without_commit_flag_no_branch_is_created(repo, git_identity) -> None:
    base = _branch(repo)
    run(repo, FakeAdapter(action=edit))
    assert _branch(repo) == base


def test_dry_run_with_commit_shows_target_branch_without_creating_it(
    repo, chain, git_identity
) -> None:
    from baton.adapter import ClaudeAdapter

    chain[1]["first"] = ClaudeAdapter()
    base = _branch(repo)
    code, out = invoke_chain(repo, chain, dry_run=True, commit=True)
    assert code == EXIT_OK and "Branch: baton/demo (would be created)" in out
    assert _branch(repo) == base


def _remote(repo: Path, tmp_path: Path) -> Path:
    bare = tmp_path.parent / f"{tmp_path.name}-remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    git(repo, "remote", "add", "origin", str(bare))
    return bare


def _rev(repo: Path, ref: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", ref], check=True, capture_output=True, text=True
    ).stdout.strip()


def test_push_implies_commit_and_updates_remote(repo, tmp_path, git_identity) -> None:
    bare = _remote(repo, tmp_path)
    code, out = run(repo, FakeAdapter(action=edit), push=True)
    assert code == EXIT_OK
    assert _log_subjects(repo)[0] == "feat: first"
    assert _rev(bare, "baton/demo") == _rev(repo, "HEAD")
    assert "Pushed: origin/baton/demo" in out


def test_push_after_each_run_keeps_remote_equal_to_head(repo, tmp_path, git_identity) -> None:
    bare = _remote(repo, tmp_path)
    run(repo, FakeAdapter(action=edit), push=True)
    run(repo, FakeAdapter(action=lambda r: (r / "two.txt").write_text("2\n")), push=True)
    assert _rev(bare, "baton/demo") == _rev(repo, "HEAD")
    assert _log_subjects(repo)[:2] == ["feat: second", "feat: first"]


def test_push_failure_keeps_commit_and_done_status(repo, git_identity) -> None:
    code, out = run(repo, FakeAdapter(action=edit), push=True)
    assert code == EXIT_FAILED
    assert _log_subjects(repo)[0] == "feat: first"
    step = plan_of(repo).steps[0]
    assert step.status == "done" and step.commit == head(repo)
    assert "Push failed" in out and "Committed:" in out
    assert "push failed" in plan_of(repo).log[-1]


def test_blocked_commit_is_not_pushed(repo, tmp_path, git_identity) -> None:
    bare = _remote(repo, tmp_path)
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    code, _ = run(repo, FakeAdapter(action=edit), push=True)
    assert code == EXIT_FAILED
    assert subprocess.run(["git", "-C", str(bare), "branch"], capture_output=True).stdout == b""


def test_dry_run_with_push_shows_remote_branch(repo, chain, git_identity) -> None:
    from baton.adapter import ClaudeAdapter

    chain[1]["first"] = ClaudeAdapter()
    code, out = invoke_chain(repo, chain, dry_run=True, push=True)
    assert code == EXIT_OK and "Would push: origin baton/demo" in out


def test_worktree_run_commits_on_branch_and_leaves_main_checkout_alone(repo, git_identity) -> None:
    base = _branch(repo)
    base_head = head(repo)
    code, out = run(repo, FakeAdapter(action=edit), worktree=True)
    assert code == EXIT_OK and "Worktree:" in out and "(created)" in out
    work = worktree_path_for(repo, "baton/demo")
    assert _branch(repo) == base and head(repo) == base_head
    assert not (repo / "new.txt").exists()
    assert _branch(work) == "baton/demo" and _log_subjects(work)[0] == "feat: first"
    assert plan_of(repo).steps[0].status == "done"  # mirrored back for `baton status`
    assert plan_of(repo).steps[0].commit == head(work)


def test_worktree_is_reused_by_the_next_run(repo, git_identity) -> None:
    run(repo, FakeAdapter(action=edit), worktree=True)
    code, out = run(
        repo, FakeAdapter(action=lambda r: (r / "b.txt").write_text("b\n")), worktree=True
    )
    work = worktree_path_for(repo, "baton/demo")
    assert code == EXIT_OK and "(reused)" in out
    assert _log_subjects(work)[:2] == ["feat: second", "feat: first"]
    assert plan_of(repo).steps[1].status == "done"


def test_existing_worktree_is_used_without_the_flag(repo, git_identity) -> None:
    run(repo, FakeAdapter(action=edit), worktree=True)
    work = worktree_path_for(repo, "baton/demo")
    code, out = run(repo, FakeAdapter(action=lambda r: (r / "b.txt").write_text("b\n")))
    assert code == EXIT_OK and f"Worktree: {work} (reused)" in out
    assert (work / "b.txt").exists() and not (repo / "b.txt").exists()


def test_no_worktree_without_the_flag_runs_in_place(repo, git_identity) -> None:
    code, out = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_OK and "Worktree:" not in out and (repo / "new.txt").exists()


def test_worktree_dirty_main_checkout_is_not_a_problem(repo, git_identity) -> None:
    (repo / "wip.txt").write_text("wip\n")
    code, _ = run(repo, FakeAdapter(action=edit), worktree=True)
    assert code == EXIT_OK and (repo / "wip.txt").read_text() == "wip\n"


def test_worktree_refuses_branch_checked_out_in_main(repo, git_identity) -> None:
    git(repo, "switch", "-c", "baton/demo")
    adapter = FakeAdapter(action=edit)
    code, out = run(repo, adapter, worktree=True)
    assert code == EXIT_FAILED and "Error:" in out and not adapter.prompts


def test_worktree_without_plan(tmp_path, git_identity) -> None:
    code, out = run(tmp_path, FakeAdapter(), worktree=True)
    assert code == EXIT_STOPPED and ".agent/plan.md" in out


def test_dry_run_with_worktree_shows_path_without_creating_it(repo, chain, git_identity) -> None:
    from baton.adapter import ClaudeAdapter

    chain[1]["first"] = ClaudeAdapter()
    code, out = invoke_chain(repo, chain, dry_run=True, worktree=True)
    work = worktree_path_for(repo, "baton/demo")
    assert code == EXIT_OK and f"Worktree: {work} (would be created)" in out
    assert not work.exists()


def test_evidence_binds_manual_candidate_and_absent_review(repo):
    import json

    from baton.review import candidate_tree

    code, _ = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_OK
    entry = next(x for x in plan_of(repo).log if x.startswith("baton-evidence: "))
    data = json.loads(entry.removeprefix("baton-evidence: "))
    assert data["verify"]["passed"] is True
    assert data["reviewer"] is None and data["findings"] is None
    assert data["tree"] == candidate_tree(repo)
    (repo / "new.txt").write_text("changed after review")
    assert data["tree"] != candidate_tree(repo)


def test_evidence_preserves_multiline_findings(repo):
    import json

    from baton.config import AgentConfig
    from baton.review import Finding, ReviewResult, evidence_entry
    from baton.verify import run_verify

    review = ReviewResult(
        AgentConfig(name="reviewer", adapter="claude", command="claude"),
        (Finding("critical", "first\n## Steps\nlast", "new.txt", 1),),
    )
    entry = evidence_entry(1, "tree", "parent", run_verify("true", repo, 10), review)
    assert "\n" not in entry
    data = json.loads(entry.removeprefix("baton-evidence: "))
    assert data["findings"][0]["message"] == review.findings[0].message


def test_implementer_roadmap_problem_stops_without_marking(repo):
    adapter = FakeAdapter(AgentResult(ok=True, text="BATON-ROADMAP-PROBLEM: contradicts M1"))
    code, out = run(repo, adapter)
    assert code == EXIT_ROADMAP_PROBLEM
    assert "contradicts M1" in out
    plan = plan_of(repo)
    assert plan.steps[0].status == "open"
    assert any("roadmap problem" in line for line in plan.log)


def test_normal_output_is_not_a_roadmap_problem(repo):
    code, _ = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_OK


@pytest.mark.parametrize("mode", ["edit", "delete", "symlink", "directory", "fifo"])
@pytest.mark.parametrize("worktree", [False, True])
def test_active_plan_tampering_restored(repo, mode, worktree, git_identity):
    def tamper(work):
        edit(work)
        path = work / ".agent-plan.md"
        if mode == "edit":
            path.write_text(path.read_text().replace("true", "touch compromised"))
        else:
            path.unlink()
            if mode == "symlink":
                path.symlink_to(work / "new.txt")
            elif mode == "directory":
                path.mkdir()
                (path / "partial.txt").write_text("preserved")
            elif mode == "fifo":
                import os

                os.mkfifo(path)

    code, output = run(repo, FakeAdapter(action=tamper), worktree=worktree)
    assert code == EXIT_FAILED
    assert "trusted plan restored" in output
    assert plan_of(repo).steps[0].status == "open"
    active = worktree_path_for(repo, "baton/demo") if worktree else repo
    assert (active / "new.txt").read_text() == "hello\n"
    assert not (active / "compromised").exists()
    if mode == "directory":
        preserved = list(active.glob("baton-replaced-plan-*/replaced-plan/partial.txt"))
        assert len(preserved) == 1
        assert preserved[0].read_text() == "preserved"


@pytest.mark.parametrize("mode", ["commit", "push", "worktree"])
def test_automatic_commit_requires_verify(repo, mode, git_identity):
    write_plan(repo, verify="")
    before = head(repo)
    adapter = FakeAdapter(action=edit)
    code, output = run(repo, adapter, **{mode: True})
    assert code == EXIT_FAILED
    assert "require a Verify command" in output
    assert not adapter.prompts
    assert head(repo) == before
    assert plan_of(repo).steps[0].status == "open"


@pytest.mark.parametrize("phase", ["implementation", "repair", "verify", "review"])
def test_plan_restored_on_failed_external_phase(repo, phase):
    from baton.next import _run_next
    from baton.review import ReviewError

    def tamper(work):
        edit(work)
        (work / ".agent-plan.md").write_text("altered instructions")

    implementation = FakeAdapter(action=edit)
    fixer = None
    reviewer = None
    if phase == "implementation":
        implementation = FakeAdapter(AgentResult(ok=False, error="failed"), action=tamper)
    elif phase == "repair":
        write_plan(repo, verify="false")
        fixer = FakeAdapter(AgentResult(ok=False, error="repair failed"), action=tamper)
    elif phase == "verify":
        write_plan(repo, verify="printf altered > .agent-plan.md; exit 1")
    else:

        def reviewer(*args):
            tamper(repo)
            raise ReviewError("review failed")

    trusted = (repo / ".agent-plan.md").read_bytes()
    output = io.StringIO()
    code = _run_next(
        repo,
        lambda step: implementation,
        output,
        agent_timeout=10,
        verify_timeout=10,
        select_fix=lambda step, escalated: fixer,
        review_step=reviewer,
    )
    assert code == EXIT_FAILED
    assert "trusted plan restored" in output.getvalue()
    restored = (repo / ".agent-plan.md").read_text()
    # The review error may be logged after restoration.
    assert restored.startswith(trusted.decode().split("## Log")[0])
    assert plan_of(repo).steps[0].status == "open"
    assert (repo / "new.txt").read_text() == "hello\n"


def test_commit_hint_is_shell_safe() -> None:
    import shlex

    from baton.next import _commit_hint

    message = 'docs: explain `rm -rf build` $HOME "q" it\'s done!'
    buf = io.StringIO()
    _commit_hint(buf, message)
    line = buf.getvalue().splitlines()[-1].strip()
    assert shlex.split(line) == ["git", "commit", "-m", message]


REPAIRED_STEPS = """### 1. [ ] feat: first
- **Why:** w
- **Changes:** `new.txt`
- **Done when:** d
- **Verify:** `true`

### 2. [ ] feat: first part two
- **Why:** w2
- **Changes:** `b.txt`
- **Done when:** d2
- **Verify:** `true`

### 3. [ ] feat: second
- **Why:** w
- **Changes:** `c.txt`
- **Done when:** d3
- **Verify:** `true`
"""

PROBLEM = AgentResult(ok=True, text="BATON-ROADMAP-PROBLEM: step is too big")


class SequenceAdapter(FakeAdapter):
    """Replies with each result in turn, then with the last one."""

    def __init__(self, *results: AgentResult, action=None) -> None:
        super().__init__(results[-1], action)
        self.results = list(results)

    def run(self, prompt: str, repo: Path, timeout: float) -> AgentResult:
        super().run(prompt, repo, timeout)
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


def repairer(reply: str | None, calls: list | None = None):
    def hook(plan, plan_text, step, reason, diff):
        if calls is not None:
            calls.append((step.number, reason, diff))
        return reply

    return hook


def repair_repo(repo: Path) -> None:
    write_plan(repo, verify="true")
    text = (repo / ".agent-plan.md").read_text(encoding="utf-8")
    (repo / ".agent-plan.md").write_text(
        text.replace("- **Why:** w\n", "- **Why:** w\n- **Changes:** c\n- **Done when:** d\n")
    )


def test_repair_then_success_continues_the_step(repo, git_identity):
    repair_repo(repo)
    calls: list = []
    adapter = SequenceAdapter(PROBLEM, AgentResult(ok=True, text="done"), action=edit)

    code, out = run(repo, adapter, commit=True, repair_plan=repairer(REPAIRED_STEPS, calls))

    assert code == EXIT_OK
    assert calls == [(1, "step is too big", calls[0][2])]
    assert "new.txt" in calls[0][2]
    plan = plan_of(repo)
    assert [s.message for s in plan.steps] == [
        "feat: first",
        "feat: first part two",
        "feat: second",
    ]
    assert plan.steps[0].status == "done"
    assert sum(1 for line in plan.log if line.startswith("plan repaired:")) == 1
    assert "Plan repaired at step 1" in out
    assert "Resuming from the partial diff" in out


def test_repair_without_commit_shows_diff_and_stops(repo):
    repair_repo(repo)

    code, out = run(repo, FakeAdapter(PROBLEM, action=edit), repair_plan=repairer(REPAIRED_STEPS))

    assert code == EXIT_STOPPED
    assert "+### 2. [ ] feat: first part two" in out
    assert len(plan_of(repo).steps) == 3
    assert plan_of(repo).steps[0].status == "open"


def test_rejected_repair_keeps_the_plan_and_stops(repo):
    repair_repo(repo)
    code, out = run(repo, FakeAdapter(PROBLEM), repair_plan=repairer("no steps here"))

    assert code == EXIT_ROADMAP_PROBLEM
    assert "rejected" in out
    after = plan_of(repo)
    assert len(after.steps) == 2
    assert any("plan repair rejected" in line for line in after.log)


def test_failed_repair_agent_stops(repo):
    repair_repo(repo)

    code, _ = run(repo, FakeAdapter(PROBLEM), repair_plan=repairer(None))

    assert code == EXIT_ROADMAP_PROBLEM
    assert any("plan repair failed" in line for line in plan_of(repo).log)


def test_needs_decision_stops_the_run(repo):
    repair_repo(repo)

    code, out = run(
        repo,
        FakeAdapter(PROBLEM),
        repair_plan=repairer("BATON-NEEDS-DECISION: pick a database"),
    )

    assert code == EXIT_ROADMAP_PROBLEM
    assert "pick a database" in out
    assert len(plan_of(repo).steps) == 2


def test_second_problem_on_the_same_step_stops(repo, git_identity):
    repair_repo(repo)
    calls: list = []

    code, _ = run(
        repo,
        FakeAdapter(PROBLEM, action=edit),
        commit=True,
        repair_plan=repairer(REPAIRED_STEPS, calls),
    )

    assert code == EXIT_ROADMAP_PROBLEM
    assert len(calls) == 1
    assert sum(1 for line in plan_of(repo).log if line.startswith("plan repaired:")) == 1


def test_without_repair_hook_behaviour_is_unchanged(repo):
    code, _ = run(repo, FakeAdapter(PROBLEM))

    assert code == EXIT_ROADMAP_PROBLEM
    assert len(plan_of(repo).steps) == 2


@pytest.fixture
def plan_repair_chain(repo, tmp_path_factory, monkeypatch):
    config = tmp_path_factory.mktemp("repair-config") / "config.toml"
    config.write_text("""[agents.worker]
adapter="claude"
command="worker"
[agents.planner-a]
adapter="claude"
command="planner-a"
[agents.planner-b]
adapter="codex"
command="planner-b"
[agents.reviewer]
adapter="claude"
command="reviewer"
provider="independent"
[routes.review]
M=["reviewer"]
[routes.implement]
M=["worker"]
[routes.plan_commits]
S=["planner-b"]
M=["planner-b"]
L=["planner-a", "planner-b"]
""")
    agents = {
        "worker": SequenceAdapter(PROBLEM, AgentResult(ok=True, text="done"), action=edit),
        "planner-a": FakeAdapter(AgentResult(ok=True, text=REPAIRED_STEPS)),
        "planner-b": FakeAdapter(AgentResult(ok=True, text=REPAIRED_STEPS)),
        "reviewer": FakeAdapter(AgentResult(ok=True, text='{"findings": []}')),
    }

    def make(agent, read_only=False):
        flags.append((agent.name, read_only))
        return agents[agent.name]

    flags: list[tuple[str, bool]] = []
    monkeypatch.setattr("baton.routed.make_adapter", make)
    repair_repo(repo)
    return config, agents, flags


def test_repair_is_routed_to_the_l_tier_planner_read_only(repo, plan_repair_chain, git_identity):
    config, agents, flags = plan_repair_chain

    code, out = invoke_chain(repo, (config, agents), commit=True)

    assert code == EXIT_OK, out
    assert len(agents["planner-a"].prompts) == 1
    assert "step is too big" in agents["planner-a"].prompts[0]
    assert agents["planner-b"].prompts == []
    assert ("planner-a", True) in flags
    assert len(plan_of(repo).steps) == 3
    assert plan_of(repo).steps[0].status == "done"


def test_limited_repair_agent_falls_back_to_the_next_one(repo, plan_repair_chain, git_identity):
    from baton.limits import UsageLimit

    config, agents, _ = plan_repair_chain
    agents["planner-a"] = FakeAdapter(AgentResult(ok=False, error="quota", limit=UsageLimit()))

    code, out = invoke_chain(repo, (config, agents), commit=True)

    assert code == EXIT_OK, out
    assert len(agents["planner-b"].prompts) == 1
    assert "feat: first part two" in [s.message for s in plan_of(repo).steps]


def test_repair_decision_request_stops_the_run(repo, plan_repair_chain, git_identity):
    config, agents, _ = plan_repair_chain
    agents["planner-a"] = FakeAdapter(
        AgentResult(ok=True, text="BATON-NEEDS-DECISION: choose a database")
    )

    code, out = invoke_chain(repo, (config, agents), commit=True)

    assert code == EXIT_ROADMAP_PROBLEM
    assert "choose a database" in out
    assert len(plan_of(repo).steps) == 2


def test_repair_in_a_worktree_is_mirrored_back(repo, plan_repair_chain, git_identity):
    config, agents, _ = plan_repair_chain

    code, out = invoke_chain(repo, (config, agents), worktree=True)

    assert code == EXIT_OK, out
    assert [s.message for s in plan_of(repo).steps][1] == "feat: first part two"
    assert any(line.startswith("plan repaired:") for line in plan_of(repo).log)


def _reviewer_returning(*finding_lists):
    """A review hook that answers with one list of findings per call, then with the last list."""
    from baton.config import AgentConfig
    from baton.review import Finding, ReviewResult

    calls: list[int] = []
    agent = AgentConfig(name="reviewer", adapter="claude", command="claude")

    def review(plan, step, raw_step):
        calls.append(1)
        findings = finding_lists[min(len(calls), len(finding_lists)) - 1]
        return ReviewResult(agent, tuple(Finding(*f) for f in findings))

    review.calls = calls
    return review


CRITICAL = ("critical", "week_start missing", "new.txt", 1)


def run_review_loop(repo, implementation, fixers, review, **kw):
    from baton.next import _run_next

    asked: list[bool] = []

    def select_fix(step, escalated):
        asked.append(escalated)
        return fixers[min(len(asked), len(fixers)) - 1]

    out = io.StringIO()
    code = _run_next(
        repo,
        lambda step: implementation,
        out,
        agent_timeout=10,
        verify_timeout=10,
        today="2026-11-19",
        select_fix=select_fix,
        review_step=review,
        **kw,
    )
    return code, out.getvalue(), asked


def test_critical_finding_is_fixed_and_reviewed_again(repo, git_identity):
    fixer = FakeAdapter(action=lambda r: (r / "fixed.txt").write_text("ok"))
    review = _reviewer_returning([CRITICAL], [("warning", "style", None, None)])

    code, out, asked = run_review_loop(repo, FakeAdapter(action=edit), [fixer], review, commit=True)

    assert code == EXIT_OK, out
    assert asked == [False] and len(review.calls) == 2
    assert "week_start missing" in fixer.prompts[0] and "new.txt:1" in fixer.prompts[0]
    assert (repo / "fixed.txt").exists()
    plan = plan_of(repo)
    assert plan.steps[0].status == "done"
    assert any("review fix round 1 (1 critical findings)" in line for line in plan.log)
    assert any("after 1 review fix rounds" in line for line in plan.log)
    import json

    evidence = json.loads(
        next(x for x in plan.log if x.startswith("baton-evidence: ")).removeprefix(
            "baton-evidence: "
        )
    )
    assert [f["severity"] for f in evidence["findings"]] == ["warning"]


def test_second_round_escalates(repo, git_identity):
    fixer = FakeAdapter(action=lambda r: (r / "fixed.txt").write_text("ok"))
    review = _reviewer_returning([CRITICAL], [CRITICAL], [])

    code, out, asked = run_review_loop(
        repo, FakeAdapter(action=edit), [fixer, fixer], review, commit=True
    )

    assert code == EXIT_OK, out
    assert asked == [False, True] and len(review.calls) == 3
    assert plan_of(repo).steps[0].status == "done"


def test_critical_after_two_rounds_stops_without_commit(repo, git_identity):
    fixer = FakeAdapter(action=edit)
    review = _reviewer_returning([CRITICAL])

    code, out, asked = run_review_loop(
        repo, FakeAdapter(action=edit), [fixer, fixer], review, commit=True
    )

    assert code == EXIT_FAILED
    assert asked == [False, True] and len(review.calls) == 3
    assert "Auto-commit blocked by critical review findings" in out
    assert plan_of(repo).steps[0].status == "pending"


def test_fixer_failure_stops_and_keeps_the_step_open(repo):
    fixer = FakeAdapter(AgentResult(ok=False, error="fix broke"))

    code, out, _ = run_review_loop(
        repo, FakeAdapter(action=edit), [fixer], _reviewer_returning([CRITICAL]), commit=True
    )

    assert code == EXIT_FAILED
    assert "The fix agent failed: fix broke" in out
    assert plan_of(repo).steps[0].status == "open"


def test_verify_failure_after_the_review_fix_stops(repo):
    write_plan(repo, verify="test ! -e broken.txt")
    fixer = FakeAdapter(action=lambda r: (r / "broken.txt").write_text("x"))

    code, out, _ = run_review_loop(
        repo, FakeAdapter(action=edit), [fixer], _reviewer_returning([CRITICAL]), commit=True
    )

    assert code == EXIT_FAILED
    assert "Verify failed after the review fix" in out
    assert any("after review fix round 1" in line for line in plan_of(repo).log)
    assert plan_of(repo).steps[0].status == "open"


def test_fixer_that_commits_stops(repo):
    def commit(r: Path) -> None:
        (r / "x.txt").write_text("x")
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "sneaky")

    code, out, _ = run_review_loop(
        repo,
        FakeAdapter(action=edit),
        [FakeAdapter(action=commit)],
        _reviewer_returning([CRITICAL]),
        commit=True,
    )

    assert code == EXIT_FAILED
    assert "fixer committed" in out


def test_no_fix_route_keeps_todays_behaviour(repo):
    review = _reviewer_returning([CRITICAL])

    code, out, asked = run_review_loop(repo, FakeAdapter(action=edit), [None], review, commit=True)

    assert code == EXIT_FAILED
    assert asked == [False] and len(review.calls) == 1
    assert "Auto-commit blocked by critical review findings" in out


def test_finding_without_a_path_is_not_sent_to_a_fixer(repo):
    review = _reviewer_returning([("critical", "vague", None, None)])
    fixer = FakeAdapter()

    code, out, asked = run_review_loop(repo, FakeAdapter(action=edit), [fixer], review, commit=True)

    assert code == EXIT_FAILED
    assert asked == [] and fixer.prompts == []


def test_warnings_do_not_start_a_fix_round(repo, git_identity):
    review = _reviewer_returning([("warning", "meh", "new.txt", 1)])
    fixer = FakeAdapter()

    code, _, asked = run_review_loop(repo, FakeAdapter(action=edit), [fixer], review, commit=True)

    assert code == EXIT_OK
    assert asked == [] and fixer.prompts == []


def test_review_fix_costs_are_added(repo, git_identity):
    fixer = FakeAdapter(AgentResult(ok=True, text="fixed", cost=0.05))
    review = _reviewer_returning([CRITICAL], [])

    code, out, _ = run_review_loop(repo, FakeAdapter(action=edit), [fixer], review, commit=True)

    assert code == EXIT_OK
    assert "Agent cost: $0.0600" in out


CRITICAL_JSON = (
    '{"findings": [{"severity": "critical", "message": "week_start missing", '
    '"path": "new.txt", "line": 1}]}'
)
CLEAN_JSON = '{"findings": []}'


@pytest.fixture
def review_fix_chain(repo, repair_chain):
    config, agents = repair_chain
    with config.open("a") as stream:
        stream.write('\n[agents.third]\nadapter="pi"\ncommand="third"\nprovider="deepseek"\n')
    config.write_text(
        config.read_text().replace('M=["second"]\nL=["second"]', 'M=["second"]\nL=["third"]')
    )
    agents["first"].action = edit
    agents["third"] = FakeAdapter(action=lambda r: (r / "fixed-l.txt").write_text("L"))
    agents["second"].action = lambda r: (r / "fixed-m.txt").write_text("M")
    write_plan(repo, verify="true")
    return config, agents


def _review_results(*replies):
    return SequenceAdapter(*(AgentResult(ok=True, text=r) for r in replies))


def test_review_fix_uses_the_tier_route_then_escalates_to_l(
    repo, review_fix_chain, routed_executions, git_identity
):
    config, agents = review_fix_chain
    agents["reviewer"] = _review_results(CRITICAL_JSON, CRITICAL_JSON, CLEAN_JSON)

    code, out = invoke_chain(repo, review_fix_chain, commit=True)

    assert code == EXIT_OK, out
    assert (
        len(agents["second"].prompts) == 1 and "week_start missing" in agents["second"].prompts[0]
    )
    assert len(agents["third"].prompts) == 1
    assert len(agents["reviewer"].prompts) == 3
    assert [e.route.tier for e in routed_executions][:3] == ["M", "M", "L"]
    assert (repo / "fixed-m.txt").exists() and (repo / "fixed-l.txt").exists()
    assert plan_of(repo).steps[0].status == "done"
    assert "Critical review findings (1): fixing with tier L" in out


def test_reviewer_never_shares_a_provider_with_a_fixer(repo, review_fix_chain, git_identity):
    config, agents = review_fix_chain
    # The only reviewer is OpenAI, like the fixer `second` (codex).
    config.write_text(config.read_text().replace('provider="independent"', 'provider="openai"'))
    agents["reviewer"] = _review_results(CRITICAL_JSON, CLEAN_JSON)

    code, out = invoke_chain(repo, review_fix_chain, commit=True)

    assert code == EXIT_FAILED
    assert len(agents["reviewer"].prompts) == 1  # the first review ran, the second never did
    assert "no eligible reviewer" in out
    assert plan_of(repo).steps[0].status == "open"


def test_worktree_run_ends_committed_with_the_final_review_as_evidence(
    repo, review_fix_chain, git_identity
):
    import json

    config, agents = review_fix_chain
    agents["reviewer"] = _review_results(CRITICAL_JSON, CLEAN_JSON)

    code, out = invoke_chain(repo, review_fix_chain, worktree=True)

    assert code == EXIT_OK, out
    plan = plan_of(repo)
    assert plan.steps[0].status == "done"
    entry = next(x for x in plan.log if x.startswith("baton-evidence: "))
    assert json.loads(entry.removeprefix("baton-evidence: "))["findings"] == []
    assert sum(x.startswith("baton-evidence: ") for x in plan.log) == 1
    assert any("review fix round 1" in line for line in plan.log)


def _two_reviewers(config, agents, first, second):
    with config.open("a") as stream:
        stream.write('\n[agents.reviewer2]\nadapter="claude"\ncommand="r2"\nprovider="other"\n')
    config.write_text(config.read_text().replace('S=["reviewer"]', 'S=["reviewer", "reviewer2"]'))
    config.write_text(config.read_text().replace('M=["reviewer"]', 'M=["reviewer", "reviewer2"]'))
    config.write_text(config.read_text().replace('L=["reviewer"]', 'L=["reviewer", "reviewer2"]'))
    agents["reviewer"] = first
    agents["reviewer2"] = second


def test_invalid_review_falls_back_to_the_next_reviewer(repo, review_fix_chain, git_identity):
    import json

    config, agents = review_fix_chain
    _two_reviewers(config, agents, _review_results("not json"), _review_results(CLEAN_JSON))

    code, out = invoke_chain(repo, review_fix_chain, worktree=True)

    assert code == EXIT_OK, out
    assert "Invalid review JSON" in out
    assert len(agents["reviewer"].prompts) == 1 and len(agents["reviewer2"].prompts) == 1
    entry = next(x for x in plan_of(repo).log if x.startswith("baton-evidence: "))
    assert "reviewer2" in json.dumps(json.loads(entry.removeprefix("baton-evidence: ")))


def test_all_reviewers_invalid_then_valid_on_the_second_pass(repo, review_fix_chain, git_identity):
    config, agents = review_fix_chain
    agents["reviewer"] = _review_results("not json", CLEAN_JSON)

    code, out = invoke_chain(repo, review_fix_chain, worktree=True)

    assert code == EXIT_OK, out
    assert "trying the route once more" in out
    assert len(agents["reviewer"].prompts) == 2


def test_review_invalid_on_both_passes_still_stops(repo, review_fix_chain, git_identity):
    config, agents = review_fix_chain
    agents["reviewer"] = _review_results("not json")

    code, out = invoke_chain(repo, review_fix_chain, worktree=True)

    assert code == EXIT_FAILED
    assert "Invalid review JSON" in out
    assert len(agents["reviewer"].prompts) == 2
    assert plan_of(repo).steps[0].status != "done"


def with_baseline(repo: Path, command: str) -> None:
    path = repo / ".agent-plan.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("Milestone: none\n", f"Milestone: none\nBaseline: `{command}`\n"))


def test_failing_baseline_stops_before_the_agent(repo: Path) -> None:
    with_baseline(repo, "echo red-base; exit 1")
    adapter = FakeAdapter(action=edit)
    code, out = run(repo, adapter)
    assert code == EXIT_BASE_FAILING == 5
    assert adapter.prompts == []
    assert plan_of(repo).steps[0].status == "open"
    assert "Base already failing" in out and "red-base" in out and "fast-forward" in out
    assert f"baseline failed at {head(repo)}" in plan_of(repo).log[-1]


def test_failing_baseline_on_a_step_commit_blames_that_step(repo: Path) -> None:
    path = repo / ".agent-plan.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace("[ ] feat: first", f"[x] – {head(repo)} feat: first"), encoding="utf-8"
    )
    with_baseline(repo, "echo red-base; exit 1")
    adapter = FakeAdapter(action=edit)
    code, out = run(repo, adapter)
    assert code == EXIT_BASE_FAILING
    assert adapter.prompts == []
    assert "Caused by step 1" in out and "Fix it on this branch" in out
    assert "base branch" not in out
    assert "caused by step 1" in plan_of(repo).log[-1]


def test_green_baseline_is_cached_per_head(repo: Path) -> None:
    marker = repo.parent / f"{repo.name}-runs"
    with_baseline(repo, f"echo x >> {marker}")
    failing = FakeAdapter(AgentResult(ok=False, text="", error="boom"))
    assert run(repo, failing)[0] == EXIT_FAILED  # step stays open, HEAD unchanged
    assert f"baseline passed at {head(repo)}" in " ".join(plan_of(repo).log)
    assert run(repo, FakeAdapter(action=edit))[0] == EXIT_OK
    # Once for the pre-step check of the cached HEAD, once after the green step Verify.
    assert marker.read_text().count("x") == 2


def test_dirty_resume_checks_the_committed_base(repo: Path) -> None:
    # Fails only while the partial diff is in the tree: must run against HEAD instead.
    with_baseline(repo, "test ! -e partial.txt")
    (repo / "partial.txt").write_text("wip\n")

    def finish(r: Path) -> None:
        edit(r)
        (r / "partial.txt").unlink()  # the step cleans up, so the post-step Baseline is green

    code, _ = run(repo, FakeAdapter(action=finish), resume=True)
    assert code == EXIT_OK
    assert f"baseline passed at {head(repo)}" in " ".join(plan_of(repo).log)


def test_baseline_red_after_green_step_verify_keeps_step_open(repo: Path) -> None:
    with_baseline(
        repo, "echo red-after; test ! -e new.txt"
    )  # green on the base, red after the step
    code, out = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_FAILED
    assert plan_of(repo).steps[0].status == "open"
    assert "red-after" in out
    assert "verify failed" in plan_of(repo).log[-1]


def test_baseline_red_after_green_step_verify_is_repaired(repo, repair_chain, routed_executions):
    write_plan(repo, verify="true")  # narrow Verify; only the Baseline notices the breakage
    with_baseline(repo, "echo base-red; test ! -e new.txt || test -e fixed.txt")
    _, agents = repair_chain
    agents["first"].action = edit
    agents["second"].action = lambda r: (r / "fixed.txt").write_text("ok\n")
    code, out = invoke_chain(repo, repair_chain)
    assert code == EXIT_OK, out
    assert "Attempting same-tier repair." in out


def test_green_baseline_after_step_verify_passes(repo: Path) -> None:
    with_baseline(repo, "true")
    code, _ = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_OK
    assert plan_of(repo).steps[0].status == "pending"


def test_baseline_equal_to_step_verify_runs_once_after_the_step(repo: Path) -> None:
    marker = repo.parent / f"{repo.name}-same"
    command = f"echo x >> {marker}"
    write_plan(repo, verify=command)
    with_baseline(repo, command)
    assert run(repo, FakeAdapter(action=edit))[0] == EXIT_OK
    assert marker.read_text().count("x") == 2  # once on the base, once after the step


def test_plan_without_baseline_logs_nothing_extra(repo: Path) -> None:
    code, out = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_OK and "Baseline" not in out
    assert not any("baseline" in line for line in plan_of(repo).log)


def test_dry_run_prints_baseline_without_running_it(repo, chain, routed_executions):
    from baton.adapter import CodexAdapter

    chain[1]["first"] = CodexAdapter()
    marker = repo.parent / f"{repo.name}-dry"
    with_baseline(repo, f"touch {marker}")
    code, out = invoke_chain(repo, chain, dry_run=True)
    assert code == EXIT_OK
    assert f"Baseline: touch {marker}" in out and not marker.exists()


@pytest.mark.parametrize(
    ("header", "step", "flag", "expected", "hint"),
    [
        (None, None, 7, "7s", "--verify-timeout"),
        ("20m", None, 7, "1200s", "plan header"),
        ("20m", "1h", 7, "3600s", "step 1"),
    ],
)
def test_verify_timeout_precedence_step_over_header_over_flag(
    repo, monkeypatch, header, step, flag, expected, hint
):
    from baton.verify import VerifyResult

    text = (repo / ".agent-plan.md").read_text()
    if header:
        text = text.replace("Milestone: none", f"Milestone: none\nVerify-Timeout: {header}")
    if step:
        text = text.replace(
            "- **Verify:** `true`", f"- **Verify:** `true`\n- **Verify-Timeout:** {step}", 1
        )
    (repo / ".agent-plan.md").write_text(text)
    seen = []

    def verify(command, cwd, timeout):
        seen.append(timeout)
        return VerifyResult(True, False, None, True, "hung", command)

    monkeypatch.setattr("baton.next.run_verify", verify)
    code, out = run(repo, FakeAdapter(action=edit), verify_timeout=flag)
    assert code == EXIT_VERIFY_TIMEOUT
    assert seen == [float(expected[:-1])]
    assert f"timed out after {expected}" in out and hint in out


def test_verify_run_is_journaled_with_duration_and_timeout_flag(repo, monkeypatch):
    from baton.runs import RunStore
    from baton.verify import VerifyResult

    monkeypatch.setattr(
        "baton.next.run_verify",
        lambda command, cwd, timeout: VerifyResult(True, False, None, True, "hung", command),
    )
    assert run(repo, FakeAdapter(action=edit))[0] == EXIT_VERIFY_TIMEOUT
    (row,) = RunStore().read_verify()
    assert (row["milestone"], row["step"], row["passed"], row["timed_out"]) == ("", 1, False, True)
    assert row["duration_s"] >= 0


def test_passing_verify_is_journaled_and_empty_verify_is_not(repo):
    from baton.runs import RunStore

    assert run(repo, FakeAdapter(action=edit))[0] == EXIT_OK
    assert [r["passed"] for r in RunStore().read_verify()] == [True]


@pytest.mark.parametrize("verify", ["`bash a.sh` (locally); `pwsh b.ps1` (CI)", "`if then fi (`"])
def test_unusable_verify_stops_before_any_agent(repo, verify):
    (repo / ".agent-plan.md").write_text(
        (repo / ".agent-plan.md").read_text().replace("`true`", verify, 1)
    )
    adapter = FakeAdapter(action=edit)
    code, out = run(repo, adapter)
    assert code == EXIT_STOPPED
    assert adapter.prompts == []
    assert "Step 1: the Verify cannot work" in out
    assert "verify unusable" in (repo / ".agent-plan.md").read_text()


def test_container_verify_only_warns(repo):
    (repo / ".agent-plan.md").write_text(
        (repo / ".agent-plan.md").read_text().replace("`true`", "`true # container-matrix`", 1)
    )
    adapter = FakeAdapter(action=edit)
    code, out = run(repo, adapter)
    assert code == EXIT_OK
    assert len(adapter.prompts) == 1
    assert "Warning: step 1's Verify is slow" in out


def _move_plan_to_agent_dir(repo: Path) -> None:
    (repo / ".agent").mkdir(exist_ok=True)
    (repo / ".agent-plan.md").rename(repo / ".agent" / "plan.md")


def test_plan_in_agent_dir_runs_and_stays_out_of_the_commit(repo, git_identity) -> None:
    _move_plan_to_agent_dir(repo)
    (repo / ".agent" / "notes.md").write_text("## 2026-11-19\n- n\n")
    code, out = run(repo, FakeAdapter(action=edit), commit=True)
    assert code == EXIT_OK, out
    shown = subprocess.run(
        ["git", "-C", str(repo), "show", "--name-only", "--format=", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert shown == ["new.txt"]
    assert "[x]" in (repo / ".agent" / "plan.md").read_text()


def test_untracked_notes_do_not_trip_the_commit_gate(repo) -> None:
    _move_plan_to_agent_dir(repo)
    (repo / ".agent" / "notes.md").write_text("n\n")
    code, out = run(repo, FakeAdapter(action=edit))
    assert code == EXIT_OK, out


def test_agent_plan_wins_over_legacy_when_both_exist(repo, git_identity) -> None:
    (repo / ".agent").mkdir()
    (repo / ".agent" / "plan.md").write_text(
        PLAN.format(s1="[ ]", verify="true").replace("feat: first", "feat: from-new")
    )
    adapter = FakeAdapter(action=edit)
    code, out = run(repo, adapter)
    assert code == EXIT_OK, out
    assert "from-new" in adapter.prompts[0]
    assert "[ ] feat: first" in (repo / ".agent-plan.md").read_text()


@pytest.mark.parametrize(("marker", "word"), [("[c]", "coach"), ("[!]", "failed")])
def test_coach_or_blocked_step_stops_without_changes(repo: Path, marker: str, word: str) -> None:
    write_plan(repo, s1=marker)
    before = (repo / ".agent-plan.md").read_text(encoding="utf-8")
    adapter = FakeAdapter(action=edit)
    code, out = run(repo, adapter)
    assert code == EXIT_STOPPED
    assert adapter.prompts == [] and not (repo / "new.txt").exists()
    assert (repo / ".agent-plan.md").read_text(encoding="utf-8") == before
    assert word in out and sum(line.startswith("Next:") for line in out.splitlines()) == 1


def test_dry_run_reports_a_coach_step(repo: Path) -> None:
    from baton.next import _dry_run

    write_plan(repo, s1="[c]")
    out = io.StringIO()
    assert _dry_run(repo, None, out) == EXIT_STOPPED  # type: ignore[arg-type]
    assert "[c]" in out.getvalue()


def _touch_extra(repo: Path) -> None:
    (repo / "listed.txt").write_text("x\n")
    (repo / "extra.txt").write_text("y\n")


def test_file_outside_changes_warns_and_logs_but_completes(repo: Path) -> None:
    _plan_naming(repo, "listed.txt")
    code, out = run(repo, FakeAdapter(action=_touch_extra))
    assert code == EXIT_OK
    assert "outside Changes: extra.txt" in out
    plan = plan_of(repo)
    assert plan.steps[0].status == "pending"
    assert any("outside Changes: extra.txt" in line for line in plan.log)


def test_only_listed_files_log_no_warning(repo: Path) -> None:
    _plan_naming(repo, "listed.txt")
    code, out = run(repo, FakeAdapter(action=lambda r: (r / "listed.txt").write_text("x\n")))
    assert code == EXIT_OK and "outside Changes" not in out
    assert not any("outside Changes" in line for line in plan_of(repo).log)
