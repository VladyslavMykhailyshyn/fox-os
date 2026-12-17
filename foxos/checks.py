"""Deterministic checks that `fox done` runs. No AI: plain git diff rules."""

from __future__ import annotations

import re

from .config import Project
from .gitops import added_lines, author_branch, changed_files
from .store import Task

TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|__tests__|e2e|spec|specs|playwright)(/|$)|(\.|_)(test|spec)\.[a-z]+$|(^|/)test_[^/]+\.py$|conftest\.py$",
    re.I,
)
SKIP_RE = re.compile(
    r"@pytest\.mark\.(skip|xfail)|pytest\.skip\(|\b(it|test|describe)\.(skip|only|fixme)\(|\bx(it|describe|test)\(|"
    r"\[(Skip|Ignore)\b|Skip\s*=|@Disabled|@Ignore|\.todo\(|unittest\.skip",
)


def is_test_path(path: str) -> bool:
    return bool(TEST_PATH_RE.search(path.replace("\\", "/")))


def test_tamper_report(proj: Project, task: Task) -> str:
    """Existing tests edited or deleted, and new skip markers, on the author branch."""
    if not task.code or not task.repo:
        return ""
    repo = proj.repo(task.repo)
    branch = author_branch(task)
    changed = [(s, p) for s, p in changed_files(repo, branch) if is_test_path(p)]
    lines: list[str] = []
    for status, path in changed:
        if status in ("M", "D", "R"):
            word = {"M": "edited", "D": "deleted", "R": "renamed"}[status]
            lines.append(f"- Existing test {word}: `{path}`")
    for path, line in added_lines(repo, branch):
        if SKIP_RE.search(line):
            lines.append(f"- New skip marker in `{path}`: `{line.strip()[:120]}`")
    if not lines:
        return ""
    return (
        "The author branch changes tests. The reviewer must explain each item in the verdict, "
        "or send the task back.\n" + "\n".join(lines)
    )


def done_checks(proj: Project):  # type: ignore[no-untyped-def]
    def run(task: Task, lane: str) -> str:
        if lane == task.role and task.step == "author":
            try:
                return test_tamper_report(proj, task)
            except Exception as exc:  # a check failure must not block the pipeline
                return f"- fox check could not run: {exc}"
        return ""
    return run
