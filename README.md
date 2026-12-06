# baton

Command-line tool that distributes the steps of a commit plan (`.agent/plan.md`) across several
coding agent CLIs (Claude Code, Codex, Antigravity, pi). See `docs/ROADMAP.md` for the plan.

## Quick start

Short path from zero to a finished roadmap. The [first run](#first-run-on-linux-or-wsl) below
walks through the same flow in detail, with a disposable repository and a minimal config.

1. **Install** Git, [uv](https://docs.astral.sh/uv/) and the GitHub CLI (`gh`), then baton:
   `uv tool install --python 3.12 .` from a checkout of this repository.
2. **Sign in** to at least one agent CLI with its own login (`claude auth login`, `codex login`,
   ...) and to GitHub (`gh auth login`). baton never handles your credentials.
3. **Configure.** Copy the bundled example and keep the agents you use in `[agents.*]` and in
   every `[routes.*]` list (`plan_roadmap`, `plan_commits`, `implement`, `fix`, `review`):
   `mkdir -p ~/.config/baton && cp src/baton/config.example.toml ~/.config/baton/config.toml`.
4. **Check.** `baton doctor` shows whether each configured CLI is on your `PATH`;
   `baton probe <agent>` confirms a login works headless (uses quota).
5. **Roadmap.** In a clean git repository with an `origin` remote on its base branch, run
   `baton roadmap "<what you want to build>" --commit` (or `--from idea.md`). The planner asks up
   to six questions with a suggested default each; press Enter to accept, or pass `--yes` to
   accept all. It writes and commits `docs/ROADMAP.md`. Review it and edit it if needed.
6. **Run.** `baton auto` plans each milestone, implements every step, opens a pull request per
   milestone, merges it when checks are green and moves on until the roadmap is done.

When an agent hits its usage limit, `baton auto` switches to the next agent of the route; when
every agent is in cooldown it waits for the earliest reset and continues the same step. It stops
at `--max-steps N` or `--max-hours H`, with `baton stop`, or on a stop rule (see
[`baton auto`](#baton-auto)). To set a cooldown by hand or to re-check an agent after signing in
again, use `baton cooldown` and `baton recheck` (see [Cooldowns and recovery](#cooldowns-and-recovery)).

## First run on Linux or WSL

The detailed variant of the [quick start](#quick-start): a disposable repository, a minimal
config and a hand-written roadmap.

### 1. Install baton and sign in

Install Git, Bash, [uv](https://docs.astral.sh/uv/), and the GitHub CLI (`gh`). The example
uses Claude Code for planning, implementation and repairs, and Codex for independent review.
Install both CLIs in the same Linux or WSL environment and put them on your `PATH`. Use a
disposable GitHub repository for this walkthrough, with permission to push branches, run
Actions, open PRs and squash-merge them.

```bash
git clone https://github.com/AdrianMeDev/baton.git
cd baton
baton_source=$PWD
uv python install 3.12
uv tool install --python 3.12 .
uv tool update-shell
```

Open a new shell or source the profile reported by `uv tool update-shell`. From the baton
source checkout, set `baton_source=$PWD` again if you opened a new shell. The uv tool copy is not
editable: after pulling new baton code, run `uv tool install --python 3.12 --reinstall .`. Then run:

```bash
baton --version
claude auth login
codex login
gh auth login --git-protocol https
gh auth setup-git
gh auth status
```

Each agent uses the login set up in its own CLI, so runs may consume your account quota.
Keep credentials in the CLI's own configuration or supported environment variables. Keep
them out of the repository, roadmap and baton config.

### 2. Configure agent routes

Create the config directory with `mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/baton"`.
Save this as `${XDG_CONFIG_HOME:-$HOME/.config}/baton/config.toml` if you want it as your default.
To keep an existing default, save the example elsewhere and export `BATON_CONFIG` with its
absolute path. These routes cover all three step sizes and reserve OpenAI for review, including
after repairs. The CLIs select their own default models.

```toml
[agents.writer]
adapter = "claude"
command = "claude"

[agents.reviewer]
adapter = "codex"
command = "codex"

[routes.plan_commits]
S = ["writer"]
M = ["writer"]
L = ["writer"]

[routes.implement]
S = ["writer"]
M = ["writer"]
L = ["writer"]

[routes.fix]
S = ["writer"]
M = ["writer"]
L = ["writer"]

[routes.review]
S = ["reviewer"]
M = ["reviewer"]
L = ["reviewer"]
```

Run `baton doctor` and check that both executables are found. To confirm the logins work in
headless mode, run `baton probe writer` and `baton probe reviewer`. Both probes use quota.

### 3. Prepare a small GitHub repository

On GitHub, create a disposable repository with a README on `main`. Enable GitHub Actions and
squash merging. Clone it with `gh repo clone OWNER/REPO` (replace `OWNER/REPO`), enter the clone,
and set your Git identity if needed:

```bash
git config user.name "Your Name"
git config user.email "you@example.com"
```

Copy the [agent instructions template](integrations/AGENTS.md) to the root as `AGENTS.md`.
Adapt it to the repository. For this example, use `bash tests/smoke.sh` as the full test
command once the smoke test exists, and remove the placeholders for unused commands.
If your Claude Code setup reads `CLAUDE.md`, add an `@AGENTS.md` import there.

Create `docs/ROADMAP.md` with the following content.

```markdown
# Roadmap: Greeting demo

## Milestones

### M1 [ ] Add a greeting command
- **Goal:** Running `bash greet.sh` prints `Hello from baton!` on its own line.
- **Includes:** Add `greet.sh`, add `tests/smoke.sh` to check its output, and document both commands in the README. Plan one commit per item in that order.
- **Done when:** `bash tests/smoke.sh` passes and the README shows how to run the command and its test.
- **Depends on:** –
- **Size:** S

## Definition of done

- The smoke test passes locally and in the pull request CI job.

## Changelog
```

Add `.github/workflows/ci.yml` so the milestone PR reports a check. The smoke test is created
by the milestone. This workflow runs when the PR is opened or updated.

```yaml
name: CI
on: pull_request
jobs:
  smoke:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: bash tests/smoke.sh
```

Commit the setup files and push the baseline to the disposable repository.

```bash
git add -A
git commit -m "chore(demo): prepare the greeting milestone"
git push origin main
git status --short --branch
```

### 4. Run and confirm the merge

Start from the clean `main` checkout. Use a repository whose files, instructions and intended
changes you trust. Baton starts the configured agent commands with your user permissions and
runs each plan's **Verify** command via `bash -c` in the checkout that contains the changes.
A worktree keeps milestone changes separate from the base checkout. Agent access depends on
the CLI's sandbox or permission mode. Keep unrelated credentials out of the environment.
Independent review sends the final patch and new file contents to the configured reviewer. The
context is bounded: a diff above 200,000 characters is truncated with a marker, untracked files
above 64 KB (or beyond 400,000 characters in total) are sent only as path, size and sha256, and
the reviewer is told which parts were not seen.

Planning and review run with the agent's read-only mode (Claude `--permission-mode plan`, Codex
`--sandbox read-only`, agy `--mode plan` with deny rules for commands and file writes); implementation and fixes may edit files. pi has no
read-only flag, so a pi planner or reviewer is not restricted; see `docs/adapters.md`.

```bash
baton doctor
baton auto
```

By default, auto plans the milestone, implements and verifies each step in a dedicated Git
worktree, commits verified and reviewed changes, and pushes the milestone branch to `origin`.
It opens a PR and squash-merges only after its checks pass and review has no critical findings.
Set `[auto] merge = false` in your config or pass `baton auto --no-merge` to stop after the PR is
published for manual inspection. Both modes push commits and open a PR.

For the merge-enabled run, look for the PR URL in the `Merged M1.` message, followed by
`Roadmap complete.` Confirm that the PR is merged and the base checkout includes the result.
Replace `<PR URL>` with the printed URL.

```bash
gh pr view '<PR URL>' --json state,mergeCommit
git status --short --branch
git rev-parse HEAD
grep -F '### M1 [x]' docs/ROADMAP.md
bash tests/smoke.sh
```

The PR state should be `MERGED`, and its merge commit should match the local HEAD.

### Editor and interactive planning

- Install the repository's [size-aware plan-commits skill](integrations/plan-commits/SKILL.md)
  by copying its directory into your agent CLI's skill directory. For example, use
  `cp -R "$baton_source/integrations/plan-commits" ~/.claude/skills/` after creating
  `~/.claude/skills`. Use the skill when you want to inspect and adjust the plan interactively.
  Each step's `Size` selects the corresponding baton route. Run `baton next` to execute one
  step and review the changes before committing.
- In Zed, open the baton source checkout and run **baton next** or **baton auto** from the task
  picker. The [project tasks](.zed/tasks.json) run `uv run baton` from that worktree's root.
  To use them in another repository, copy the two task entries and change the commands to
  `baton next` and `baton auto` to use the installed CLI there.

## Configuration

baton looks for its configuration in this order:

1. `--config <path>`
2. `$BATON_CONFIG`
3. `$XDG_CONFIG_HOME/baton/config.toml`
4. `~/.config/baton/config.toml`

If none exists, the bundled example (`src/baton/config.example.toml`) is used. To start, copy it:

```
mkdir -p ~/.config/baton
cp src/baton/config.example.toml ~/.config/baton/config.toml
```

Each `[agents.<name>]` table needs `adapter` (`claude`, `codex`, `agy` or `pi`) and `command`.
The optional `model` takes an ID supported by your CLI and account. pi accepts a provider-qualified
model like `openrouter/deepseek/deepseek-chat`. The optional `provider` identifies the model
provider for cross-provider review. Claude and Codex default to Anthropic and OpenAI, respectively.
Set `provider` explicitly for agy and pi when using cross-provider review.

Routes are ordered lists of configured agent names. The bundled example defines S, M and L for
each role (`plan_roadmap`, `plan_commits`, `implement`, `fix`, and `review`).

```toml
[routes.implement]
S = ["pi-ollama", "claude-haiku"]
M = ["claude-sonnet", "codex"]
L = ["claude-sonnet", "agy", "codex"]
```

`baton next` tries the implementation chain in order, skipping active cooldowns and continuing
with the next available agent after a usage-limit failure. Each configured name runs at most once
per implementation or fix attempt. `--agent NAME` pins implementation only; fixes and review
still use their configured role routes. Agents-only configs use the first configured Claude
agent by default and retain verification without automatic repair or review. Milestone planning commands
use the `plan_commits` route.

## Usage

```
baton --version
baton doctor    # shows the configured agents and whether their CLIs are in PATH
```

`doctor` exits with 0 for a valid config (missing CLIs are marked, not treated as errors) and with
1 for an invalid config.

### `baton probe`

```
baton probe <agent> [--prompt TEXT] [--model NAME] [--tty] [--timeout S] [--record PATH] [--dry-run]
```

Starts the configured agent CLI headless with a tiny read-only request in an empty temporary
directory and prints the call, exit code, duration, stdout and stderr. `--record PATH` saves a
redacted JSON recording (home path, e-mail addresses and UUIDs removed), `--tty` runs the agent
through a pseudo-terminal, `--dry-run` only prints the call. The exit code is 0 only if the agent
exited with 0. A live probe uses your login's quota. Results per CLI: `docs/adapters.md`.

### `baton status`

```
baton status [--path DIR]
```

Read-only overview of the repository in `DIR` (default: current directory): the milestone from
the roadmap, all steps of the plan with their markers and Size/Risk, the current and next step, and
the commit gate. If the previous step is implemented (`[~]`) but not committed, the gate is blocked
and `status` prints the `git add -A` / `git commit -m "<message>"` hint. If it is already committed,
`status` reports that the step can be marked `[x]`; it never modifies any file. Exit code 0, or 1 for
an unreadable or malformed plan, configuration or cooldown state. Configured agents are shown
even without a plan: each has either an active cooldown with a local reset time (including zone
and UTC offset), or no active cooldown. This is local eligibility information, not a live account
check. `status` never starts an agent or writes state.

### `baton roadmap`

```
baton roadmap [idea] [--from FILE] [--path DIR] [--agent NAME] [--tier {S,M,L}] [--yes] [--commit] [--timeout S] [--dry-run]
```

Turns an idea into `docs/ROADMAP.md` headless, like `/plan-roadmap`. Pass the idea as text or
with `--from FILE`.

1. **Check.** An existing `.agent/ROADMAP.md`, `docs/ROADMAP.md` or `ROADMAP.md` is never
   overwritten. With `--commit`
   the working tree must be clean, because the roadmap is committed with `git add -A`.
2. **Questions.** The `plan_roadmap` route (tier `L` unless `--tier` is given) reads the idea and
   a read-only project summary (README, docs, manifests, file list, `git log`) and may ask up to
   six questions, each with a suggested default. baton asks them in the terminal; Enter takes the
   default. `--yes` and a non-interactive stdin take all defaults.
3. **Roadmap.** A second call writes the roadmap in the `/plan-roadmap` format. baton validates
   it (milestones numbered from M0 or M1, all open, Goal, Done when, Size S/M/L, 3–8 commits per
   milestone, Definition of done) and gives the planner the errors once. A second failure writes
   nothing.
4. **Write.** baton writes `docs/ROADMAP.md`. `--commit` commits it as `docs: add roadmap`;
   without it baton prints the commands, because `baton plan` needs a clean working tree.

The planner must not change anything: a moved HEAD or a changed working tree rejects the run.
A usage limit moves on to the next agent of the route. Exit code 0 means a roadmap was written,
1 an agent, validation or config error, 2 nothing was started (no idea, existing roadmap, dirty
tree), 3 every agent is in cooldown. `--dry-run` prints the command and the question prompt and
changes nothing.

### `baton audit`

```
baton audit [--path DIR] [--agent NAME] [--tier {S,M,L}] [--max-batches N] [--jobs N] [--commit] [--timeout S] [--dry-run]
baton audit --fix [--path DIR] [--max-steps N] [--max-hours H] [--no-merge] [--timeout S] [--verify-timeout S]
```

Reviews the whole codebase for security problems and code smells, writes the result to
`docs/AUDIT.md` and, after you have looked at it, fixes the findings like `baton auto`. It runs in
two phases with a human checkpoint in between, like `baton roadmap` and `baton auto`.

**Phase 1 – report (`baton audit`).**

1. **Inventory.** Every file tracked at the current HEAD (the *Base* of the audit) is listed under
   its folder. Never sent to an agent, listed as `[-]` with the reason: symlinks, submodules,
   binary or non-UTF-8 files, files over about 60 000 characters, lockfiles and likely secrets
   (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `*.p12`, `*.pfx`). Contents are read from the Base
   commit, so a resumed audit stays consistent; a moved HEAD only prints a warning.
2. **Scan.** The open files of one folder, up to about 60 000 characters, form a batch. The
   `review` route (tier `M` unless `--tier`; `--agent` picks an agent) gets the contents inside
   the prompt and runs read-only in an empty temporary directory. The reply is strict JSON; an
   invalid reply is retried once with the error, then the run stops and the batch stays open.
   After every batch the file is saved: `[x]` per file with its finding count and one line per
   finding, `F<n> · severity · security|smell · path:line – message`. `--jobs N` reviews up to N
   batches at the same time (default 1); see **Parallel scan** below.
3. **Plan.** When every file is reviewed, the `plan_roadmap` route (tier `L`) turns the findings
   into fix milestones (`### M1 [ ] Audit: <name>`, 3–8 commits each, security before smells) and
   a list of suggestions for new features. baton validates the reply (every critical and warning
   finding in exactly one milestone, no unknown ids) and allows one retry. The planner must not
   change HEAD or the working tree. Suggestions are only written down; move the ones you want into
   `docs/ROADMAP.md` (`/plan-roadmap`).

`docs/AUDIT.md` has the sections Scope, Inventory, Findings, Milestones, Suggestions, Definition of
done and Changelog, and is a valid roadmap. Review it, then commit it (`git add docs/AUDIT.md &&
git commit -m "docs: add code audit"`) or let `--commit` do it (needs a clean working tree).

**Resume.** The scan never waits for cooldowns: when every agent of the route is limited it stops
with exit code 3; run `baton audit` again to continue at the next open batch. A finished audit is
a no-op. `--max-batches N` stops after N started batches. `--dry-run` prints file, skip and batch
counts, the command and the first prompt (with `--jobs`, the number of workers) and changes nothing.

**Parallel scan (`--jobs N`).** Only the scan runs in parallel; the plan and `--fix` stay
sequential, and `--jobs` cannot be combined with `--fix`. Each worker has its own agent, but
`docs/AUDIT.md` is written by one thread, in batch order, so the file and the `F<n>` ids are the
same as with `--jobs 1`. If a batch fails or the route is exhausted, no new batch is started, the
running ones finish and every finished batch is recorded; the exit code is 3 if any worker was
exhausted, else 1, and a rerun continues at the open batches. The speed-up depends on the provider:
subscription quotas are the bottleneck and more workers reach a usage limit sooner, while
high-limit API routes gain most.

**Phase 2 – fix (`baton audit --fix`).** Requires a complete scan, a valid fix plan and a
committed, unmodified `docs/AUDIT.md`; otherwise it names the missing phase and exits with 2. It
then runs `baton auto --roadmap docs/AUDIT.md`: one branch and PR per audit milestone (named
`baton/m1-audit-…`), merged or, with `--no-merge`, published for review. Without critical or
warning findings there is nothing to fix and `--fix` exits with 0. Auto's budgets, cooldown waits
and exit codes apply. `--fix` cannot be combined with the scan options.

**Cost and privacy.** The scan sends the contents of all reviewable files to the configured
providers and uses their quota; use `--dry-run` and `--max-batches` to see and limit it first.

### `baton plan`

```
baton plan [--path DIR] [--milestone ID] [--roadmap PATH] [--agent NAME] [--tier {S,M,L}] [--timeout S] [--dry-run]
```

Plans a roadmap milestone headless, like `/plan-commits`, and writes `.agent/plan.md` for
`baton next`.

1. **Select.** baton reads `.agent/ROADMAP.md`, else `docs/ROADMAP.md`, else `ROADMAP.md` (`--roadmap PATH` names another file
   inside the checkout, e.g. `docs/AUDIT.md`) and takes the first `[ ]`
   milestone whose dependencies are all `[x]`, or the one named by `--milestone`. A done,
   skipped or blocked milestone stops the run.
2. **Check.** An existing `.agent/plan.md` or legacy `.agent-plan.md` with open or pending steps is
   never replaced; a plan with only done/skipped steps is. The working tree must be clean (ignoring
   `.agent/` and `.agent-plan.md`).
3. **Plan.** The `plan_commits` route runs in the repo root. The tier comes from `--tier`, the
   milestone's `Size`, or `M` in that order; `--agent` selects a named agent. The prompt carries
   the plan-commits rules (one step = one commit, 3–8 steps, Verify and Size per step), the
   milestone section and the roadmap's Architecture, Decisions and Definition of done. A usage
   limit records a cooldown and restarts planning on the next agent of the route.
4. **Validate and retry once.** baton takes the reply from `# Plan:` on, replaces the header
   (`Created`, `Branch`, `Base`, `Milestone`) with real values and validates it: 3–8 steps numbered
   1..n, all `[ ]`, Conventional Commits messages, Why/Changes/Done when/Verify, Size S/M/L,
   `## Goal`, matching milestone. If it fails, the planner gets the errors once more. A second
   failure stops without writing a plan.
5. **Write.** baton writes `.agent/plan.md`, adds `.agent/` to `.git/info/exclude`, and sets an
   untracked roadmap's milestone to `[~]`. For a tracked roadmap the plan's first and last steps
   change the milestone status in their commits.

The planner must not change anything: a moved HEAD, a changed working tree or a written
plan file (either location) rejects the run (the plan file is restored; other edits stay for you to review).
Exit code 0 means a plan was written. Exit code 1 indicates a planner, validation, config or
roadmap error. Exit code 2 means nothing was started: no roadmap, no plannable milestone, an
unfinished plan or a dirty tree. `--timeout` (default 1800 s) limits each planner call;
`--dry-run` prints the milestone, the command and the prompt and changes nothing.

### `baton next`

```
baton next [--path DIR] [--agent NAME] [--tier {S,M,L}] [--timeout S] [--verify-timeout S] [--dry-run]
          [--commit] [--push] [--worktree] [--resume]
```

Implements exactly one plan step and stops for your commit. The tier comes from `--tier`, the
step’s `Size` field, or `M` in that order. `--agent` selects a named agent directly. For example,
`baton next --agent codex --dry-run` previews Codex, and `baton next --tier L` uses the large
implementation route. `--resume` continues the open step from the partial diff a limited agent
or a plan repair left in the working tree; without it a dirty tree with an open step is refused.

1. **Gate.** If a step is `[~]` and committed (HEAD is newer than the noted hash), it is marked
   `[x]` and the run continues. If it is not committed yet, baton prints the changed files and the
   `git add -A` / `git commit -m "<message>"` hint and stops. If the changes were discarded
   (clean tree, HEAD unchanged), it stops as well. A dirty tree without a `[~]` step also refuses
   to start, so the agent never mixes its work with yours.
2. **Implement.** baton prints the effective tier and agent, then runs the selected CLI in the
   repo root with the prompt for the first open step. See the adapter notes for implementation
   modes and a smoke test. [Adapter notes](docs/adapters.md)
3. **Check HEAD and hand off.** After every attempt, including failures, baton checks HEAD.
   A moved HEAD stops the run. A usage-limit failure records a cooldown and passes the same step
   to the next available agent in the same working tree, with staged and unstaged diffs and
   untracked paths. An agent that fails without a usage limit (for example `denied read_file`)
   and did not move HEAD gets a 15 minute cooldown and the next agent continues the same way. If
   every agent of the route failed like this, the last error ends the run with exit code 1; it
   never waits. A moved HEAD stays a hard stop.
4. **Baseline.** If the plan header has a ``Baseline: `<command>` `` line (the project's full
   check), baton runs it on the current HEAD before it starts an agent. A failing baseline stops
   the run with exit code 5 ("base already failing") and records it in the Log: the step is not
   to blame, so no implementation or repair starts. A pass is cached in the Log per HEAD
   (`baseline passed at <hash>`), so the baseline runs once per step; use a fast command. A
   failure is re-run each time. On `--resume` the working tree holds a partial diff, so the
   baseline runs in a temporary detached worktree of HEAD and leaves the diff alone. Plans
   without `Baseline:` skip this step. Fix a red base on the base branch, then fast-forward the
   milestone branch. `--dry-run` prints the command without running it.
5. **Verify.** baton runs the step's **Verify** command itself (`bash -c` in the repo root); its
   result, not the agent's, decides. Before that, every existing path the step names in backticks
   under **Changes** is checked with `git check-ignore -v`. A file that git ignores would be
   missing from the commit, so it counts as a failed Verify and the repair prompt names the
   ignoring rule and line.
6. **Repair.** In routed configs, a failed Verify invokes the effective tier's `fix` route in
   the existing working tree with the failing command, exit/timeout and bounded output. baton
   reruns the original Verify command. A second failure invokes `routes.fix.L` once, including
   when the starting tier is already L. A third failure stops with the latest diagnostic and
   preserved edits. Agent errors, changed HEAD or exhausted routes stop immediately.
7. **Review.** After successful Verify, or explicit omission of Verify, routed steps require a
   valid independent review. baton excludes every provider that participated in implementation
   or fixes, including partial work before quota handoff. Each reviewer receives the final diff
   and complete new-file contents in its prompt and runs in a fresh temporary directory. Quota
   failures can try the next eligible reviewer; ordinary errors or invalid findings stop the run.
8. **Mark and report.** The step becomes `[~] (on <HEAD>)`, a Log line is added, and the report
   lists changed files, verification, reviewer and findings grouped as **CRITICAL**, **WARNING**
   and **INFORMATIONAL**, followed by commit commands. A valid review with critical findings
   still reaches `[~]`: you decide whether to commit. The Log records reviewer and severity
   counts. Plain `baton next` leaves committing and pushing to you.

Exit code 0 means the step is ready to commit. Steps without Verify are reported as unverified.
Exit code 1 indicates an agent, Verify, review, plan or config error. Failed verification or
review leaves the step open and records the failure in the Log. Exit code 5 means the plan's
`Baseline:` command already fails on HEAD; no agent was started. Exit code 2 means the run stopped
before starting an agent because of the gate, a dirty tree, a missing plan or no open steps.
`--timeout` (default 1800 s) limits each implementation, fix or review agent call;
`--verify-timeout` (default 900 s) limits the Verify command. `--dry-run` prints the step, the command and the prompt and changes nothing.

A Verify that times out does not start repair or fix agents (each would wait out the same timeout
again): `baton next` exits with code 6, the diff stays in the tree and the step stays open;
`baton auto` stops as `recoverable` with a `Next:` line. The timeout comes from the step's
`- **Verify-Timeout:** 30m` bullet, else the plan header's `Verify-Timeout: 30m` line, else
`--verify-timeout` (units `s`, `m`, `h`). A Verify must be exactly one shell command in backticks
that bash can parse (no prose, no second command) and should finish within about 5 minutes: an
unparsable one stops `baton next` with exit code 2 before any agent runs, and `baton plan` makes
the planner retry. A Verify that runs `container-matrix`, `docker` or `podman` only prints a
warning in `baton next` but is rejected in fresh plans; container checks belong to CI. The agent
prompts say that baton runs Verify itself and that the agent must not repeat it or start
containers. After pulling this change, reinstall the uv tool copy
(`uv tool install --python 3.12 --reinstall .`).

The agent can edit your working tree and may use your account quota. Review the diff before
committing.

### `baton auto`

```
baton auto [--path DIR] [--roadmap PATH] [--max-steps N] [--max-hours H] [--no-merge] [--timeout S] [--verify-timeout S]
baton stop [--path DIR]
```

Works through the whole roadmap without stops for review: for each milestone it runs `baton plan`,
every step with `baton next --worktree --push`, publishes the PR and merges it with
`baton pr --merge`, then fast-forwards the base checkout (`git fetch` + `git merge --ff-only
origin/<base>`) and removes the milestone worktree. Start it from a clean checkout of the base
branch (e.g. `main`) with an `origin` remote; a dirty or diverged base is a stop, never forced.

- **Waiting:** when every agent of a route is in cooldown, baton waits for the earliest reset
  (sleeping in chunks of at most five minutes and re-reading the cooldowns, so `baton recheck`
  ends the wait early). After a quota stop the step continues from its partial diff.
- **Resuming:** just run `baton auto` again. The position is derived from the plan file, the
  roadmap, git and `~/.local/state/baton/auto.json`; a step recorded as in progress continues from
  its partial diff. Plain `baton next` still refuses a dirty tree with an open step.
- **Stop rules:** a step failed after escalation, a failing `Baseline:` ("base already failing",
  see [`baton next`](#baton-next); the step stays in progress for the next run), merge refused (CI red, critical finding, PR not
  mergeable), a `BATON-ROADMAP-PROBLEM: <reason>` line from the planner or from an implementer
  whose plan repair failed or was not allowed ([Plan repair](#plan-repair)), budget
  reached (`--max-steps`, `--max-hours`; per run, across milestones), `baton stop`, or a base
  checkout that cannot be fast-forwarded. `--no-merge` stops after the PR is published.
- **Stop classes:** every stop prints its reason and exactly one `Next: <action> (<class>)` line
  and appends a `stop` event to `runs.jsonl` (ignored by `baton stats`). `recoverable` (step
  failed, limit wait, budget, stop request, planning failed): `baton auto` again usually
  continues. `needs-human` (failing base, roadmap problem, PR not merged, no progress, bad
  roadmap state): fix or decide first. The notification carries the same hint.
- **`baton stop`** sets a stop request that `baton auto` honors before the next step or while
  waiting; the current agent run finishes first. A request made before `baton auto` starts is
  cleared on start.
- **Exit codes:** `baton auto` 0 = roadmap complete (or PR published with `--no-merge`),
  1 = stopped by a rule, 2 = not started (not a repository, invalid config, bad flag).
  `baton next` and `baton plan` additionally use 3 = every agent of the route is in cooldown and
  4 = roadmap problem reported; `baton next` also 5 = the plan's baseline already fails and
  6 = the step's Verify timed out (no repair is started).

Optional defaults in the config (flags win):

```toml
[auto]
notify = "notify-send"   # "none" (default) | "notify-send" | "ntfy"
ntfy_url = "https://ntfy.sh/my-private-topic"   # required for notify = "ntfy"
merge = true             # false: stop after the PR is published
max_steps = 50
max_hours = 12
# recheck_interval_seconds = 300  # optional periodic cooldown probes
```

Set `auto.recheck_interval_seconds` to a positive number to periodically probe cooling agents
while waiting. A parsed successful probe clears the observed cooldown and resumes the run.
Failed probes keep waiting. The interval defaults to disabled. Rechecks use the configured
command and model, respect daily eligibility and the remaining run deadline, and check stop
requests between probes. Each probe uses the existing read-only request and existing credentials.
Probes retain the existing usage accounting.

Notifications go out when a milestone is merged, the roadmap is complete, a PR awaits review and on
every stop. They contain only the milestone, the stop reason and the PR URL, never diffs or agent
output; a failing notifier is logged and never stops the run. ntfy topics are readable by anyone
who knows the URL, so choose an unguessable one.

### Auto-commit, branches and worktrees

By default baton stops for your commit. Three opt-in flags change that:

- `--commit` commits a step that passed Verify and review with the plan's commit message and
  marks it `[x] – <hash>`. `.agent/` is never staged, git hooks run normally, and the
  commit uses your git identity. Before the first step baton creates (or switches to) the branch
  `baton/m<n>-<milestone-slug>` from the current HEAD; plans without a milestone use
  `baton/<plan-title-slug>`. Switching needs a clean tree (exit 2 otherwise). With a tracked
  roadmap the milestone becomes `[~]` inside the first commit and `[x]` plus a Changelog line
  inside the last one, so the roadmap changes only in those two commits.
- `--push` implies `--commit` and runs `git push -u origin <branch>` after each commit. A failed
  push exits 1, but the commit and the `[x]` status stay.
- `--worktree` implies `--commit` and works in a dedicated worktree under
  `$XDG_STATE_HOME/baton/worktrees/`, so your checkout (branch, HEAD, files) stays untouched.
  The plan is copied in on creation and mirrored back after every run, so `baton status` in your
  checkout shows the progress.
- Without `--worktree`, an existing worktree of the plan's milestone branch is reused
  automatically (`Worktree: <path> (reused)`), so `baton next` finds the earlier steps from any
  directory. `baton status` shows that worktree's plan (the leading copy) and warns when your
  checkout's copy differs. Every command also resolves the main repository root, so starting
  `baton` inside a milestone worktree or a subdirectory behaves like starting it in the checkout.

A `critical` review finding blocks the auto-commit: the step stays `[~]` with the changes in the
tree and baton exits 1 so you decide. `warning` and `informational` findings are reported and
logged only. A failing commit hook has the same effect. `--dry-run` prints the target branch.

### Fix and independent review routes

Configure each tier you use. Fixes use the selected implementation tier first and L on escalation;
review uses the selected implementation tier. For example, with the bundled agent definitions:

```toml
[routes.fix]
S = ["claude-haiku", "codex"]
M = ["claude-sonnet", "agy", "codex"]
L = ["claude-opus", "codex-astra", "agy"]

[routes.review]
S = ["claude-opus", "codex-astra", "agy"]
M = ["claude-opus", "codex-astra", "agy"]
L = ["claude-opus", "codex-astra", "agy"]
```

Opus and Astra are example L fix agents. Routes resolve only when needed: a passing Verify
requires no fix route, while review is required even when Verify is absent. Missing required
routes produce a diagnostic. Cooldowns and quota handoffs apply within each attempt; a handoff
does not consume another repair attempt. The maximum is one implementation attempt and two
repair attempts, with up to three Verify runs; each attempt may try multiple configured agents.

Provider identity is compared after trimming whitespace and ignoring case. Names sharing a
provider, such as Claude aliases and pi configured with `provider = "anthropic"`, cannot review
one another. Claude defaults to `anthropic`, Codex to `openai`; set the actual model provider for
agy and pi, including models accessed through OpenRouter. An unknown author's provider or no
eligible reviewer stops the run. Include a third independent provider if fixes may use both
Anthropic and OpenAI. `--agent` does not override either fix or review selection.

Reviewers must return JSON such as:

```json
{"findings": [{"severity": "warning", "message": "Missing boundary test", "path": "tests/test_widget.py", "line": 12}]}
```

`{"findings": []}` is a valid clean review. Empty text, prose, malformed JSON or invalid severity
values are review failures. Such a reviewer counts as failed for that attempt only (no cooldown)
and the next reviewer of the route is tried; if all were invalid, the route runs once more before
the step stops with the parse error. Review inputs contain complete untracked files and a final patch;
symlinks are represented by their targets and binary new files by base64. The temporary working
directory prevents accidental edits to the candidate through relative paths; it is not a security
sandbox. A changed candidate or HEAD during review invalidates the result. `--dry-run` starts no
implementation, fix or review subprocess and does not resolve review routes.

#### Review fix loop

A review with a `critical` finding does not stop the run at once. If the finding names a file
and a `[routes.fix]` route exists, baton hands the critical findings to the fix route, runs the
step's Verify again and has the step reviewed anew:

- **Trigger.** Only `critical` findings that all carry a `path`. Warnings and informational
  findings stay in the report and the pull request. A critical finding without a location, a
  missing `[routes.fix]`, or a config without routes keeps the old behavior: no auto-commit.
- **Rounds.** At most two: the first with the fix route of the step's tier, the second with tier L.
  Each round is fix, then Verify, then review. A failed fix agent, a moved HEAD or a failing Verify
  after a fix stops the run and leaves the changes in the working tree (the Verify repair loop does
  not run again).
- **Independence.** Fix agents count as authors, so the new review still comes from another
  provider. If none is left, the run stops with `no eligible reviewer`.
- **Evidence.** Only the last review goes into the `baton-evidence` line, bound to the final tree,
  so the milestone pull request sees the reviewed state. Every round is logged as
  `step n: review fix round k`, and the step's note says `after k review fix rounds`.
- **Cost.** A critical finding can add up to two fix runs and two reviews to a step. The reported
  agent cost includes the fix runs. A critical finding that remains after two rounds blocks the
  auto-commit as before.

To replay the full offline quality loop, including partial quota work and provider exclusion:

```bash
uv run pytest -q tests/test_next.py -k cli_quality_loop
```

### Cooldowns and recovery

```bash
baton cooldown claude-sonnet 2h
baton status
# After waiting for reset or signing in manually with the official CLI:
baton recheck claude-sonnet --timeout 120
```

`cooldown` requires a configured agent and a positive whole duration with `s`, `m` or `h`
(e.g. `30m`). Deadlines are stored in UTC in `$XDG_STATE_HOME/baton/limits.json`, falling back
to `~/.local/state/baton/limits.json`. They apply to that configured name across repositories.
Writes are locked and atomic; unreadable or malformed state produces an error without replacing it.
An agent becomes eligible at its deadline; expired entries may remain in the file.

A detected limit uses a parsed reset time when usable. Missing, ambiguous or past reset times
use a **1 hour fallback**, stated in the output. Supported hints include timezone-aware ISO
timestamps and relative seconds/minutes/hours; detailed fields are in [adapter notes](docs/adapters.md#usage-limit-classification).

`recheck <agent> [--timeout S]` bypasses cooldown selection and probes only that agent in an
empty temporary directory using your existing CLI login. It uses quota. Exit 0 requires parsed
success, which clears only the observed cooldown; a newer cooldown set during the probe survives.
Another quota failure refreshes the deadline and exits 1. Other failures preserve the cooldown
and exit 1. Login and account selection remain manual.
`probe` remains a diagnostic command based on process exit status; use `recheck` for availability,
especially with pi, whose provider failures can exit 0.

If a chain is exhausted, baton leaves edits intact and the step open. Review and preserve that
partial work before retrying: `baton next` refuses a dirty tree without a pending `[~]` step.
Automatic continuation with partial edits happens within the current invocation.

Optional per-agent patterns **replace** the defaults. Use Python regex strings in a non-empty
array; invalid, blank and empty-text-matching patterns are rejected:

```toml
[agents.custom]
adapter = "pi"
command = "pi"
limit_patterns = ['usage[_ -]limit', 'insufficient_quota', 'provider credits exhausted']
```

Only failures are classified; successful answers mentioning limits remain successful. Generic
HTTP 429 alone does not imply exhausted usage. All four adapters have simulated quota coverage;
real M1 recordings cover success and ordinary errors only. On 2026-11-18, the user explicitly
waived the real quota recording requirement for M5 acceptance, based on the passing offline
tests. No real quota response has been captured. To reproduce the offline recovery sequence:

```bash
uv run pytest -q tests/test_next.py -k cli_limit_recovery
```

### Plan repair

When an implementing agent replies `BATON-ROADMAP-PROBLEM: <reason>` because the plan itself has a
gap (a missing prerequisite, a step that is too big), `baton next` and `baton auto` try to repair
the plan once instead of stopping the run.

- **Who.** The `plan_commits` route at tier `L`, read-only like `baton plan`; a limited agent
  hands over to the next one, which starts afresh. It gets the reason, the whole plan, the problem
  step and the partial diff. Configs without `[routes.*]` skip repair. A problem reported by the
  roadmap planner (`baton plan`) is not repaired.
- **What may change.** Only the problem step and the steps after it: extend, insert or split.
  baton, not the agent, writes the plan file, and only after validating the reply. Steps
  before the problem step, the header and all `baton-evidence` log lines stay byte-identical.
  Replaced steps are open, numbered without gaps, have a Conventional Commits message and
  non-empty Why, Changes, Done when and Verify, and the plan has at most 12 steps (the 3–8 limit
  of fresh plans does not apply).
- **Once per step.** baton logs `plan repaired: step N: <reason> | old: <titles> | new: <titles>`;
  a second problem on the same step stops the run.
- **Continuing.** The partial diff stays in the tree and the step continues from it, like
  `baton next --resume`. With `--commit`, `--worktree` and `baton auto` that happens at once.
  Without `--commit`, baton writes the repair, prints the plan diff and stops (exit code 2) so you
  can review it; then run `baton next --resume`.
- **When it stops anyway** (exit code 4, plan unchanged, reason in the Log): the repair agent
  failed or every agent is in cooldown, its reply did not validate, it answered
  `BATON-NEEDS-DECISION: <reason>` because the fix needs your decision (product behavior,
  destructive change, new dependency, architecture), or the step was already repaired.
- **Review.** The pull request body of a milestone lists every repair under "Plan repairs" with
  the reason and the old and new step titles.

### Plan format

baton reads and writes the files of the `/plan-commits`, `/next`, `/plan-roadmap` and `/next-all`
skills (layout from `agent-workspace`):

- **Plan:** `.agent/plan.md`. A legacy `.agent-plan.md` in the repository root is still read; when
  both exist `.agent/plan.md` wins. baton never moves or deletes the legacy file, and an open plan
  in either location blocks `baton plan`. `.agent/` is added to `.git/info/exclude`, is ignored by
  the commit gate and is never staged.
- **Roadmap:** `.agent/ROADMAP.md`, then `docs/ROADMAP.md`, then `ROADMAP.md`. `baton roadmap`
  still writes `docs/ROADMAP.md` and refuses when any of the three exists.
- **Notes, glossary, ADRs:** implementing agents read `.agent/GLOSSARY.md` and `.agent/adr/` when
  they exist and work test-first. In `baton auto` worktrees baton copies the plan, glossary and ADRs
  in and appends new `## ` entries of the worktree's `.agent/notes.md` to the main checkout's file.

Step markers are `[ ]` open, `[~] (on <hash>)` implemented and
waiting for the commit, `[x] – <hash>` committed, `[-]` skipped, plus two that only the skills write:
`[c]` (coach mode, you implement the step) and `[!]` (blocked by `/next-all`). A `[c]` or `[!]`
step before the first open step stops `baton next` and `baton auto` with `needs-human` and a
`Next:` line; baton never writes either marker and counts them as unfinished. Writes are in place (markers, hash
suffixes, Log and Changelog lines only), so hand edits survive. Each step may carry an optional
`- **Size:** S|M|L` bullet (required in plans from `baton plan`; it routes the step) and an optional
`- **Risk:** low|medium|high – <reason>` bullet (shown by `status` and `next`, listed under Open in
the pull request when `high`; a malformed value is a validation error, it never changes routing);
unknown bullets are ignored. If a step changes files outside its **Changes**, `baton next` prints a
warning and adds a Log line; it does not stop. An optional header line
``Baseline: `<command>` `` names the project's full check, which must already pass on the base
commit (see [`baton next`](#baton-next)); an optional `Verify-Timeout: 30m` header line (and a
`Verify-Timeout` step bullet) sets the Verify timeout; `baton plan` asks the planner for it. Structural errors (no `## Steps`, unknown
marker, duplicate step numbers) are reported with the line number. A repair appends a
`plan repaired:` line to the `## Log` and rewrites the open steps; see [Plan repair](#plan-repair).

## Security

baton automates coding agents; it is not a sandbox.

- **User rights.** Agent CLIs and each step's **Verify** command run as your user, in your
  checkout or worktree, with your environment and credentials. Only Codex implementation runs
  are confined by its `--sandbox workspace-write`. Claude is restricted by permission flags
  (edits allowed, Bash allowed, `git` denied), agy by `--mode accept-edits` and rules that allow
  commands but deny `git`; pi has no such restriction.
- **Guards, not isolation.** baton checks that HEAD did not move, that the plan file is
  unchanged and that the working tree matches what was verified. These checks detect many
  mistakes; they do not stop an agent from reading or changing files elsewhere on your machine.
- **Read-only roles.** Planning and review run with the read-only mode of Claude, Codex and agy
  (agy also gets deny rules for commands and file writes; see `docs/adapters.md`). pi has no read-only flag, so a pi planner or reviewer is unrestricted.
- **Plan repair.** The repair agent uses the read-only planning mode (not for pi, see above) and
  cannot write the plan file: baton restores the file if it changes and applies only a
  validated reply. It can still rewrite the open steps that your implementing agents then follow,
  so repairs are bounded (open steps from the problem step on, at most 12 steps, one repair per
  step), written to the plan Log and listed in the pull request. Review them there.
- **Everything is committed and pushed.** `baton next --commit` and `baton auto` stage with
  `git add -A`, and auto pushes and opens a PR. Secrets or generated files that are not in
  `.gitignore` will be committed and pushed.
- **Data sent out.** Prompts, plan steps, diffs and untracked file contents (bounded, see review)
  go to the configured providers. ntfy topics are readable by anyone who knows the name; keep
  messages and topic names free of secrets.
- **Code audit.** `baton audit` sends the contents of every reviewable tracked file to the
  providers of your `review` and `plan_roadmap` routes. Symlinks, binary and oversized files,
  lockfiles and likely secrets (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `*.p12`, `*.pfx`) are never
  sent, but the filter works on file names: a secret in an ordinary file is sent. File contents
  are given to the reviewer as data and marked as not-instructions, which reduces but does not
  rule out prompt injection from the audited code. The reviewer runs read-only in an empty
  temporary directory; findings are written only to `docs/AUDIT.md`.
- **Recommendation.** Run `baton auto` unattended only in a VM or container with a dedicated
  checkout and credentials that can do no more than push a branch and open a PR. An OS-level
  sandbox for implementing agents is not part of baton yet.

## Development

```
uv sync
uv run pytest -q
uv run ruff check
uv run ruff format --check
```

Zed has tasks for tests, lint, formatting, doctor, next and auto. CI
(`.github/workflows/ci.yml`) runs lint, the format check, tests and doctor on Python 3.12 and 3.14.

### Publish a milestone pull request

After all plan steps are committed or explicitly skipped, run:

```sh
baton pr
baton pr --merge
baton pr --path /path/to/repository
```

Publication requires Git, an authenticated GitHub CLI (`gh auth login`), a GitHub
`origin`, and permission to push the milestone branch. The plan's `Branch` names
the starting base branch. Run on the existing `baton/...` milestone branch or
from the main checkout when that branch has a registered worktree. Baton uses
the worktree's plan and leaves the main checkout on its current branch.

The default command pushes the branch and creates a PR with the sections of
`PR-FORMAT.md`: Summary (goal and one bullet per commit), Testing (each step's
Verify command, identical commands once), Review (a table of critical, warning
and informational findings per step, plus the critical and warning findings with
`path:line`) and Open (skipped steps, plan repairs, `Risk: high` steps, entries of
`.agent/notes.md` dated on or after the plan's `Created:` date, and the reasons
that block automatic merge).
Retries refresh the matching open PR; a matching merged revision is recognized.
A closed unmerged PR must be reopened before retrying. If creation fails after
push, run the same command again.

`--merge` requires successful recorded checks and independent review evidence
for every published commit, with no critical findings. Legacy plans can publish,
but missing or stale evidence prevents automatic merge. CI must report checks;
Baton waits up to five minutes for pending or initially absent checks. Failed CI,
a changed head, rejected merge or timeout prints the PR URL and a stopping reason.
Merging uses squash and requires the exact published head SHA. Success is reported
only after GitHub confirms that revision merged.

Live acceptance (use a designated disposable GitHub test repository):

1. Configure authenticated `gh`, a GitHub origin and CI on Python 3.12 and 3.14.
2. Complete a milestone through `baton next --commit` with independent review.
3. Run `baton pr`, inspect its report, then `baton pr --merge`. Record the URL and
   confirm the PR is merged after both CI jobs pass. Repeat to check recognition.
4. In another milestone, introduce a change whose step verification passes but
   whose remote CI fails. Run `baton pr --merge`. Record the URL, the CI failure
   output and confirm the PR remains open. Repeat to verify it reuses that PR.

Offline CLI acceptance runs with `uv run pytest -q tests/test_pr_acceptance.py`;
it uses temporary repositories, a bare push destination and a stateful fake `gh`.

### Usage statistics

`baton stats` reads the shared XDG state journal across repositories, grouped by
configured agent name (including removed agents). It counts routed planning,
implementation, fix and review attempts, including failures, retries and handoffs.
Probes, rechecks, previews and cooldown skips do not count.

```text
Agent  Attempts  Seconds  Tokens
claude  3  45.100  12000 (partial; 1 unknown)
```

When `baton next` has run a Verify, a second table follows with the runs, seconds and timeouts per
milestone step (`Verify  Runs  Seconds  Timeouts`, e.g. `M15 step 1  2  34.500  1`); it is absent
without such runs, and the agent table is unchanged.

Seconds are summed process durations; tokens are provider-reported totals. Cache
and reasoning breakdowns are counted once. Unknown measurements are explicit;
partial totals sum the known values. Interrupted attempts still count. The journal
contains usage metadata only, without prompts, output or diffs.

Configure allowances and distribution inside each `[agents.NAME]` table:

```toml
[agents.fast]
adapter = "claude"
command = "claude"
daily_run_budget = 100
weight = 2
```

`daily_run_budget` is an optional positive integer; omission means unlimited.
Each dispatch reserves a slot, even if interrupted. A pinned agent also obeys its
cap. Budgets and distribution counts reset at midnight UTC. Exhaustion reports
the next reset; auto stops so it can be resumed later.

`weight` is an optional positive integer. If any route member has an explicit
weight, baton chooses the eligible agent with the lowest daily attempt count
divided by its weight. Other members use weight 1; ties follow route order.
Weights 2 and 1 give four and two starts over six eligible attempts. Daily counts
include all routed roles and repositories for the same agent name. Without any
explicit weights, routes retain their configured order. Cooldowns, budget caps
and reviewer provider exclusions still apply. Selection and slot reservation
share a lock across baton processes.
