import pytest
from test_next import PLAN, git

from baton.plan import PlanError
from baton.pr import milestone_report


def test_open_steps_block_publication(tmp_path):
    with pytest.raises(PlanError, match="Complete"):
        milestone_report(tmp_path, PLAN.format(s1="[ ]", verify="true"))


def test_legacy_report_is_ineligible(tmp_path):
    from baton.git import head

    git(tmp_path, "init")
    (tmp_path / "a").write_text("a")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    base = head(tmp_path)
    (tmp_path / "a").write_text("b")
    git(tmp_path, "commit", "-am", "step")
    commit = head(tmp_path)
    text = PLAN.format(s1=f"[x] – {commit}", verify="true").replace("abc1234", base)
    text = text.replace("### 2. [ ]", "### 2. [-]")
    report = milestone_report(tmp_path, text)
    assert "skipped" in report.body
    assert report.blockers and "unknown" in report.body


@pytest.mark.parametrize(
    "critical,stale,extra",
    [(False, False, False), (True, False, False), (False, True, False), (False, False, True)],
)
def test_review_eligibility(tmp_path, critical, stale, extra):
    from baton.config import AgentConfig
    from baton.git import head
    from baton.review import Finding, ReviewResult, candidate_tree, evidence_entry
    from baton.verify import run_verify

    git(tmp_path, "init")
    (tmp_path / "a").write_text("base")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    base = head(tmp_path, short=False)
    (tmp_path / "a").write_text("candidate")
    review = ReviewResult(
        AgentConfig(name="reviewer", adapter="claude", command="claude"),
        (Finding("critical", "problem"),) if critical else (),
    )
    evidence = evidence_entry(
        1, candidate_tree(tmp_path), base, run_verify("true", tmp_path, 10), review
    )
    if stale:
        (tmp_path / "a").write_text("changed")
    git(tmp_path, "commit", "-am", "step")
    commit = head(tmp_path)
    if extra:
        (tmp_path / "a").write_text("extra")
        git(tmp_path, "commit", "-am", "extra")
    text = PLAN.format(s1=f"[x] – {commit}", verify="true").replace("abc1234", base)
    text = text.replace("### 2. [ ]", "### 2. [-]") + "- " + evidence + "\n"
    report = milestone_report(tmp_path, text)
    assert bool(report.blockers) == (critical or stale or extra)


def _finished(tmp_path, log_lines=()):
    from baton.git import head

    git(tmp_path, "init")
    (tmp_path / "a").write_text("a")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    base = head(tmp_path, short=False)
    (tmp_path / "a").write_text("b")
    git(tmp_path, "commit", "-am", "step")
    commit = head(tmp_path)
    text = PLAN.format(s1=f"[x] – {commit}", verify="true").replace("abc1234", base)
    text = text.replace("### 2. [ ]", "### 2. [-]")
    return text + "".join(f"- {line}\n" for line in log_lines)


def test_report_lists_plan_repairs(tmp_path):
    entry = (
        "plan repaired: step 2: needs a base | old: feat: second | new: chore: base; feat: second"
    )

    report = milestone_report(tmp_path, _finished(tmp_path, [entry]))

    open_part = report.body.split("## Open", 1)[1]
    assert "- Plan repair, step 2: needs a base" in open_part
    assert "  - was: feat: second" in open_part
    assert "  - now: chore: base; feat: second" in open_part


def test_report_without_repairs_has_no_repair_section(tmp_path):
    report = milestone_report(tmp_path, _finished(tmp_path, ["2026-11-19: step 1 note"]))

    assert "Plan repair" not in report.body


@pytest.mark.parametrize("marker", ["[c]", "[!]"])
def test_coach_and_blocked_steps_block_publication(tmp_path, marker):
    with pytest.raises(PlanError, match="Complete"):
        milestone_report(tmp_path, PLAN.format(s1=marker, verify="true"))


def _sections(body):
    return [ln for ln in body.splitlines() if ln.startswith("## ")]


def test_body_uses_pr_format_sections(tmp_path):
    report = milestone_report(tmp_path, _finished(tmp_path))

    assert _sections(report.body) == ["## Summary", "## Testing", "## Review", "## Open"]
    summary = report.body.split("## Testing")[0]
    assert "w" in summary
    assert " step \u2013 `w`" in summary  # `<hash>` <commit subject> – <why>


def test_testing_and_review_show_verified_step(tmp_path):
    from baton.config import AgentConfig
    from baton.git import head
    from baton.review import Finding, ReviewResult, candidate_tree, evidence_entry
    from baton.verify import run_verify

    git(tmp_path, "init")
    (tmp_path / "a").write_text("base")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    base = head(tmp_path, short=False)
    (tmp_path / "a").write_text("candidate")
    review = ReviewResult(
        AgentConfig(name="reviewer", adapter="claude", command="claude"),
        (Finding("warning", "odd", "a", 3), Finding("informational", "fyi")),
    )
    evidence = evidence_entry(
        1, candidate_tree(tmp_path), base, run_verify("true", tmp_path, 10), review
    )
    git(tmp_path, "commit", "-am", "step")
    commit = head(tmp_path)
    text = PLAN.format(s1=f"[x] – {commit}", verify="true").replace("abc1234", base)
    text = text.replace("### 2. [ ]", "### 2. [-]") + "- " + evidence + "\n"
    report = milestone_report(tmp_path, text)

    testing = report.body.split("## Testing")[1].split("## Review")[0]
    review_part = report.body.split("## Review")[1].split("## Open")[0]
    assert testing.count("`true` \u2192 passed") == 1
    assert "| 1 | 0 | 1 | 1 |" in review_part
    assert "a:3" in review_part and "odd" in review_part
    assert "fyi" not in review_part
    assert "Independent reviewer: reviewer" in review_part
    assert not report.blockers


def test_review_table_has_baton_severities(tmp_path):
    report = milestone_report(tmp_path, _finished(tmp_path))
    review = report.body.split("## Review")[1].split("## Open")[0]

    assert "| Step | critical | warning | informational |" in review


def test_open_lists_risk_high_and_notes_since_created(tmp_path):
    text = _finished(tmp_path).replace(
        "- **Why:** w\n- **Verify:** `true`\n\n### 2.",
        "- **Why:** w\n- **Risk:** high \u2013 shared parser\n- **Verify:** `true`\n\n### 2.",
    )
    notes = tmp_path / ".agent" / "notes.md"
    notes.parent.mkdir()
    notes.write_text(
        "## 2026-11-01 old entry\n- **Finding:** before\n\n"
        "## 2026-11-19 new entry\n- **Finding:** after\n"
    )
    report = milestone_report(tmp_path, text)
    open_part = report.body.split("## Open")[1]

    assert "Risk high" in open_part and "shared parser" in open_part
    assert "Notes: 1 entry" in open_part
    assert "new entry" not in open_part
    assert "old entry" not in open_part
    assert "skipped" in open_part


def test_notes_are_read_from_the_given_notes_repo(tmp_path):
    main = tmp_path / "main"
    notes = main / ".agent" / "notes.md"
    notes.parent.mkdir(parents=True)
    notes.write_text("## 2026-11-19 main checkout entry\n- **Finding:** x\n")
    work = tmp_path / "work"
    work.mkdir()
    report = milestone_report(work, _finished(work), notes_repo=main)

    assert "Notes: 1 entry" in report.body.split("## Open")[1]


def test_testing_section_does_not_claim_manual_checks_are_none(tmp_path):
    report = milestone_report(tmp_path, _finished(tmp_path))

    assert "Manual checks" not in report.body


def test_full_report_body_and_blockers_are_pinned(tmp_path):
    from baton.config import AgentConfig
    from baton.git import head
    from baton.review import Finding, ReviewResult, candidate_tree, evidence_entry
    from baton.verify import run_verify

    git(tmp_path, "init")
    (tmp_path / "a").write_text("base")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    base = head(tmp_path, short=False)
    reviewer = AgentConfig(name="reviewer", adapter="claude", command="claude")

    def step(content, command, findings, *, stale=False):
        parent = head(tmp_path, short=False)
        (tmp_path / "a").write_text(content)
        review = ReviewResult(reviewer, findings)
        entry = evidence_entry(
            0, candidate_tree(tmp_path), parent, run_verify(command, tmp_path, 10), review
        )
        if stale:
            (tmp_path / "a").write_text(content + " changed")
        git(tmp_path, "commit", "-am", f"subject {content}")
        return head(tmp_path), entry

    c1, e1 = step(
        "one",
        "true",
        (
            Finding("critical", "broken", "src/x.py", 7),
            Finding("warning", "odd", "a"),
            Finding("warning", "loose"),
            Finding("informational", "fyi"),
        ),
    )
    c2, e2 = step("two", "true", (), stale=True)
    c4, e4 = step("four", "false", ())
    entries = [e.replace('"step": 0', f'"step": {n}') for n, e in ((1, e1), (2, e2), (4, e4))]
    repair = (
        "plan repaired: step 2: needs a base | old: feat: second | new: chore: base; feat: second"
    )
    text = (
        f"# Plan: Pinned\nCreated: 2026-11-18 · Branch: main · Base: {base}\n"
        "Milestone: none\n\n## Goal\nPin the report.\n\n## Steps\n\n"
        f"### 1. [x] – {c1} feat: one\n- **Why:** first\n- **Verify:** `true`\n\n"
        f"### 2. [x] – {c2} feat: two\n- **Why:** second\n- **Verify:** `true`\n\n"
        "### 3. [-] feat: three\n- **Why:** third\n- **Verify:** `true`\n\n"
        f"### 4. [x] – {c4} feat: four\n- **Why:** fourth\n"
        "- **Risk:** high – shared parser\n- **Verify:** `false`\n\n"
        "## Log\n- 2026-11-18: created\n" + "".join(f"- {line}\n" for line in [*entries, repair])
    )
    notes = tmp_path / ".agent" / "notes.md"
    notes.parent.mkdir()
    notes.write_text("## 2026-11-19 a note\n- **Finding:** x\n")

    report = milestone_report(tmp_path, text)

    assert report.title == "Pinned"
    assert report.body == (
        "## Summary\nPin the report.\n\n"
        f"- `{c1[:7]}` subject one – `first`\n"
        f"- `{c2[:7]}` subject two – `second`\n"
        f"- `{c4[:7]}` subject four – `fourth`\n\n"
        "## Testing\n"
        "- `true` → passed\n"
        "- `false` → unknown or failed\n\n"
        "## Review\n"
        "Independent reviewer: reviewer\n"
        "| Step | critical | warning | informational |\n|---|---|---|---|\n"
        "| 1 | 1 | 2 | 1 |\n"
        "| 2 | unknown | unknown | unknown |\n"
        "| 4 | 0 | 0 | 0 |\n\n"
        "- Step 1 critical: `broken` (`src/x.py:7`)\n"
        "- Step 1 warning: `odd` (`a`)\n"
        "- Step 1 warning: `loose`\n\n"
        "## Open\n"
        "- Step 3 skipped: feat: three\n"
        "- Step 4 Risk high: shared parser\n"
        "- Plan repair, step 2: needs a base\n"
        "  - was: feat: second\n"
        "  - now: chore: base; feat: second\n"
        "- Notes: 1 entry in local `.agent/notes.md` since the plan was created\n"
        "- Merge blocker: Step 1: critical finding\n"
        "- Merge blocker: Step 2: missing or stale review evidence\n"
        "- Merge blocker: Step 4: checks unknown or failed\n"
    )
    assert report.blockers == (
        "Step 1: critical finding",
        "Step 2: missing or stale review evidence",
        "Step 4: checks unknown or failed",
    )


def test_untrusted_text_is_rendered_as_code_spans(tmp_path):
    from baton.config import AgentConfig
    from baton.git import head
    from baton.review import Finding, ReviewResult, candidate_tree, evidence_entry
    from baton.verify import run_verify

    git(tmp_path, "init")
    (tmp_path / "a").write_text("base")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    base = head(tmp_path, short=False)
    (tmp_path / "a").write_text("candidate")
    message = "@octocat see [x](http://evil.test) <b>hi</b>`\nnext"
    review = ReviewResult(
        AgentConfig(name="reviewer", adapter="claude", command="claude"),
        (Finding("warning", message, "@team/[p].py", 3),),
    )
    evidence = evidence_entry(
        1, candidate_tree(tmp_path), base, run_verify("true", tmp_path, 10), review
    )
    git(tmp_path, "commit", "-am", "step")
    commit = head(tmp_path)
    text = PLAN.format(s1=f"[x] – {commit}", verify="true").replace("abc1234", base)
    text = text.replace("### 2. [ ]", "### 2. [-]") + "- " + evidence + "\n"
    text = text.replace("**Why:** w", "**Why:** ping @octocat [y](http://evil.test)", 1)
    body = milestone_report(tmp_path, text).body

    assert (
        "- Step 1 warning: ``@octocat see [x](http://evil.test) <b>hi</b>` next`` "
        "(`@team/[p].py:3`)" in body
    )
    assert "– `ping @octocat [y](http://evil.test)`" in body
