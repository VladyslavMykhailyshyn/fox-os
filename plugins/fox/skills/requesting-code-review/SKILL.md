---
name: requesting-code-review
description: Use when completing tasks, implementing major features, or before merging to verify work meets requirements
---

<!-- Third-party content. Source: https://github.com/obra/superpowers/blob/522986dabe61efd8bee711a6ffe30df679cf6195/skills/requesting-code-review/SKILL.md ; commit 522986dabe61efd8bee711a6ffe30df679cf6195 ; license MIT (copy in LICENSE next to this file). Reviewed 2026-12-17, see docs/research/tools-adopted.md. Body is unchanged except where the Fox adaptation block says otherwise. -->

## Fox adaptation (overrides the text below)
- In Fox, a separate `reviewer` lane reviews the branch. Do not dispatch subagents yourself. The link `code-reviewer.md` and the `superpowers:*` skills are not copied.
- Use this skill for two things only: the context a review needs (description, requirements, base and head SHA) and how to rank findings.
- Map the severities to Fox: Critical and Important are **must**. Minor is **nit**. Only **must** blocks.

---

# Requesting Code Review

Dispatch a code reviewer subagent to catch issues before they cascade. The reviewer gets precisely crafted context for evaluation — never your session's history.

**Core principle:** Review early, review often.

## When to Request Review

**Mandatory:**
- After completing major feature
- Before merge to main

**Optional but valuable:**
- When stuck (fresh perspective)
- Before refactoring (baseline check)
- After fixing complex bug

**Executing a plan?** superpowers:subagent-driven-development reviews each task with its own task reviewer, and both it and superpowers:executing-plans end with one whole-branch review using the upstream code-reviewer template (not copied). Follow their review steps; don't add a review of your own after each task.

## How to Request

**1. Get git SHAs:**
```bash
BASE_SHA=$(git rev-parse HEAD~1)  # or: git merge-base origin/main HEAD
HEAD_SHA=$(git rev-parse HEAD)
```

**2. Dispatch code reviewer subagent:**

Dispatch a `general-purpose` subagent, filling the template at the upstream code-reviewer template (not copied)

**Placeholders:**
- `[DESCRIPTION]` - Brief summary of what you built
- `[PLAN_OR_REQUIREMENTS]` - What it should do
- `[BASE_SHA]` - Starting commit
- `[HEAD_SHA]` - Ending commit

**3. Act on feedback:**
- Fix Critical issues immediately
- Fix Important issues before proceeding
- Note Minor issues for later
- Push back if reviewer is wrong (with reasoning)

## Common Rationalizations

| Excuse | Reality |
|--------|---------|
| "I'll just review the diff myself instead of dispatching a reviewer" | You're the coordinator — reviewing the diff inline burns the context window you need to keep driving the work. Dispatch a reviewer subagent: the diff and the evaluation live in its context, and only the findings come back to you. |
| "The reviewer needs my whole session history to understand the change" | Hand it precisely crafted context, never your session's history. That keeps the reviewer on the work product, not your thought process. |

## Red Flags

**Never:**
- Skip review because "it's simple"
- Ignore Critical issues
- Proceed with unfixed Important issues
- Argue with valid technical feedback

**If reviewer wrong:**
- Push back with technical reasoning
- Show code/tests that prove it works
- Request clarification

See the upstream code-reviewer template (not copied).
