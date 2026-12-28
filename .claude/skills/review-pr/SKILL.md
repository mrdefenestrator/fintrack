---
name: review-pr
description: Review a fintrack pull request with a fresh, limited-context subagent for correctness, code quality, consistency with the project's conventions, and readability. Use when asked to review a PR or branch, or to get a second opinion on work before merging.
argument-hint: "[PR number or branch; default: current branch]"
---

# Review a PR with a fresh subagent

The point is a reviewer that **hasn't seen how the change was made**, so it
judges the code on its own. Give it only the target and the brief below — no
summary of the work, no design rationale, no list of known issues.

## 1. Find the target

- No argument: the current branch, compared with `main`.
- A PR number: look up its head branch with
  `gh api repos/mrdefenestrator/fintrack/pulls/<n> --jq '.head.ref, .title, .body'`
  and fetch that branch if it isn't checked out. Note the issue(s) it closes.
- A branch name: use it, compared with `main`.

Fill in `<TARGET>`, `<RANGE>`, and `<PURPOSE>` (the PR title, or the linked
issue's title, in one line) below. Leave the rest of the brief as is.

## 2. Spawn the reviewer

Call the Agent tool with `subagent_type: "general-purpose"`, in the foreground
(`run_in_background: false`), and this prompt:

```
Review a change in the git repo at /home/user/fintrack (a personal finance
tracker: Flask + HTMX + SQLAlchemy Core + Alembic + Click CLI). The change is
<TARGET>; see it with `git diff <RANGE>` and `git log <RANGE>`. Its purpose:
<PURPOSE>.

Read CLAUDE.md and the relevant parts of DESIGN.md first: they define the
project's conventions (repository pattern, grouped-sheet invariants, read-only
cell greying in edit mode, CLI/web parity, snapshot scoping, the Claude API
privacy rule, migrations, testing). Then read the changed files and enough of
the surrounding code to judge them in context.

Review for:
1. Correctness: bugs and edge cases (validation and escaping of user input,
   empty and missing values, renames and deletes, snapshot copy/delete and
   cross-snapshot leaks, migrations matching the models, the HTMX edit flow,
   sorting and filters, empty states).
2. Code quality: duplication, needless complexity, dead code, naming.
3. Consistency with existing conventions: compare with similar existing
   features (other tables and their repositories, other sheet columns, other
   CLI command groups, other migrations and their tests).
4. Readability: comments, docstrings, and doc updates (DESIGN.md / CLAUDE.md)
   accurate and in the house style.

Do NOT modify files, commit, push, or comment on GitHub. You may run
read-only commands and the unit tests for the touched areas (e.g.
`uv run pytest tests/<area> -q`, `uv run ruff check fintrack/ web/ tests/`).
Don't run e2e tests.

Report a concise list of findings, most important first. For each: file:line,
severity (bug / should-fix / nit), what's wrong, and a concrete suggested fix.
Only report what you verified by reading the code; say so when unsure. Skip
praise. If an area looks fine, one line is enough.
```

## 3. Report back

- Relay the findings to the user, grouped by severity, in your own words.
  The agent's report isn't shown to them.
- Check each finding against the code before you call it real. Say which ones
  you agree with, which you don't, and why.
- Don't fix anything, push, or comment on the PR unless the user asks.
