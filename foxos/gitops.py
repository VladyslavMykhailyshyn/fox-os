"""Git helpers: worktrees and branches for task lanes. Argument lists only, never a shell."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

from .config import FoxError, Project, Repo
from .store import Task
from .winproc import no_window_flags


def git(repo: Path, *args: str, check: bool = True, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=no_window_flags(),
        )
    except subprocess.TimeoutExpired:
        proc = subprocess.CompletedProcess(["git", *args], 124, "", f"timed out after {timeout} s")
    if check and proc.returncode != 0:
        raise FoxError(f"git {' '.join(args)} failed in {repo}: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc


def head_state(path: Path) -> tuple[str, str, bool]:
    """(HEAD sha, HEAD tree sha, has uncommitted changes) of a worktree."""
    sha = git(path, "rev-parse", "HEAD").stdout.strip()
    tree = git(path, "rev-parse", "HEAD^{tree}").stdout.strip()
    dirty = bool(git(path, "status", "--porcelain", "--untracked-files=no").stdout.strip())
    return sha, tree, dirty


def branch_exists(repo: Path, branch: str) -> bool:
    return git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0


def ref_exists(repo: Path, ref: str) -> bool:
    return git(repo, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return git(repo, "merge-base", "--is-ancestor", older, newer, check=False).returncode == 0


REMOTE = "origin"
FETCH_EVERY = 60.0  # seconds; one fetch per repo per tick is enough
_fetched: dict[str, float] = {}


def fetch_target(repo: Repo) -> None:
    """`git fetch origin <target>`, at most once a minute per repo. Failures are ignored (offline)."""
    key = f"{repo.path}|{repo.target}"
    if time.monotonic() - _fetched.get(key, -FETCH_EVERY) < FETCH_EVERY:
        return
    _fetched[key] = time.monotonic()
    if git(repo.path, "remote", "get-url", REMOTE, check=False).returncode != 0:
        return
    git(repo.path, "fetch", "--quiet", REMOTE, repo.target, check=False, timeout=20)


def base_ref(repo: Repo, fetch: bool = True) -> str:
    """Newest known state of the target branch: `origin/<target>` or local `<target>`.

    Releases with ship push-main push to origin, so the local target branch falls behind.
    Diffs and new branches must use the remote branch then. When the local branch is ahead
    (ship none: release fast-forwards the local checkout), the local branch is newer.
    """
    if fetch:
        fetch_target(repo)
    remote = f"{REMOTE}/{repo.target}"
    if not ref_exists(repo.path, f"refs/remotes/{remote}"):
        return repo.target
    if not ref_exists(repo.path, f"refs/heads/{repo.target}"):
        return remote
    if is_ancestor(repo.path, remote, repo.target):
        return repo.target
    return remote  # local is behind, equal handled above, or diverged: the remote is what ships


def ensure_excluded(repo: Path) -> None:
    """Keep .fox/ out of `git status` of the repo without a commit (local exclude)."""
    proc = git(repo, "rev-parse", "--git-common-dir", check=False)
    if proc.returncode != 0:
        return
    common = Path(proc.stdout.strip())
    if not common.is_absolute():
        common = repo / common
    exclude = common / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if "/.fox/" not in text.splitlines():
        exclude.write_text(text.rstrip("\n") + ("\n" if text else "") + "/.fox/\n", encoding="utf-8")


def wt_path(proj: Project, name: str) -> Path:
    return proj.fox_dir / "wt" / name


def worktree_branch(path: Path) -> str | None:
    """Branch checked out in the worktree at path, or None if path is not a working git worktree."""
    if not (path / ".git").exists():
        return None
    proc = git(path, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    if proc.returncode != 0:
        return "" if git(path, "rev-parse", "--git-dir", check=False).returncode == 0 else None
    return proc.stdout.strip()


class WorktreeBusy(FoxError):
    """A stale folder at a worktree path cannot be removed now (often a session that is still closing).
    The scheduler retries it on the next tick instead of asking the owner at once."""


RETRY_DELAYS = (0.2, 0.5, 1.0)  # seconds between removal tries (Windows releases handles late)


def _inside_wt(path: Path) -> bool:
    """True only for a folder directly inside <project>/.fox/wt/ (never the wt folder itself)."""
    return path.parent.name == "wt" and path.parent.parent.name == ".fox"


def _scan(path: Path) -> tuple[list[Path], bool]:
    """(directories bottom-up, has_files). Symlinks and junctions count as files and are never followed."""
    dirs: list[Path] = []
    has_files = False
    stack = [path]
    while stack:
        cur = stack.pop()
        dirs.append(cur)
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        has_files = True
                    else:
                        stack.append(Path(entry.path))
        except OSError:
            has_files = True  # cannot read it: treat it as not safe to delete
    dirs.sort(key=lambda d: len(d.parts), reverse=True)
    return dirs, has_files


def remove_empty_tree(path: Path) -> bool:
    """Remove a folder that holds only empty folders, bottom-up with `os.rmdir`, with short retries
    and a read-only reset. Returns True when the folder is gone. Never touches files or symlink targets."""
    for delay in (*RETRY_DELAYS, None):
        dirs, has_files = _scan(path)
        if has_files:
            return False
        for d in dirs:
            try:
                os.rmdir(d)
            except FileNotFoundError:
                pass
            except OSError:
                try:
                    os.chmod(d, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)  # read-only attribute on Windows
                    os.rmdir(d)
                except OSError:
                    pass
        if not path.exists():
            return True
        if delay is None:
            return False
        time.sleep(delay)
    return False


def _registered(repo: Repo, path: Path) -> bool:
    out = git(repo.path, "worktree", "list", "--porcelain", check=False).stdout
    want = os.path.normcase(os.path.abspath(path))
    return any(line.startswith("worktree ") and os.path.normcase(os.path.abspath(line[9:].strip())) == want
               for line in out.splitlines())


def clear_path(repo: Repo, path: Path) -> None:
    """Remove a stale folder at a worktree path (only directly inside <project>/.fox/wt/).

    A registered worktree goes through `git worktree remove --force`. A folder with only empty
    folders is removed with `os.rmdir`. An unregistered folder with files is never deleted by fox.
    If the folder stays, raise WorktreeBusy; the scheduler retries on the next tick.
    """
    if not path.exists() and not path.is_symlink():
        return
    if not _inside_wt(path):
        raise FoxError(f"fox does not remove {path.as_posix()}: it is not a folder inside .fox/wt/")
    if path.is_symlink():
        raise FoxError(f"fox does not remove {path.as_posix()}: it is a link. Remove the link by hand.")
    was_registered = _registered(repo, path)
    if was_registered:
        git(repo.path, "worktree", "remove", "--force", str(path), check=False)
    if path.exists():
        remove_empty_tree(path)
    git(repo.path, "worktree", "prune", check=False)
    if not path.exists():
        return
    _dirs, has_files = _scan(path)
    if has_files and was_registered:
        raise WorktreeBusy(
            f"worktree folder {path.as_posix()} is a registered worktree and git could not remove it (files in use?). "
            f"Command: git -C {repo.path.as_posix()} worktree remove --force '{path}'")
    if has_files:
        raise WorktreeBusy(
            f"worktree folder {path.as_posix()} exists, holds files and fox does not delete files outside a git worktree remove, so it keeps it. "
            f"Check it, then remove it: powershell Remove-Item -LiteralPath '{path}' -Recurse -Force")
    raise WorktreeBusy(
        f"worktree folder {path.as_posix()} is empty but cannot be removed (a session may still use it as its folder). "
        f"Command: powershell Remove-Item -LiteralPath '{path}' -Recurse -Force")


def ensure_worktree(proj: Project, repo: Repo, name: str, branch: str, base: str) -> Path:
    """Worktree .fox/wt/<name> on <branch>; the branch starts from <base> when new.

    An existing worktree is reused (a relaunched lane keeps its work). A folder that is not a
    worktree is removed; if that fails, fox raises a clear error (launch counts it as a failed attempt).
    """
    path = wt_path(proj, name)
    ensure_excluded(repo.path)
    if worktree_branch(path) is not None:
        return path
    clear_path(repo, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    git(repo.path, "worktree", "prune", check=False)
    if branch_exists(repo.path, branch):
        git(repo.path, "worktree", "add", str(path), branch)
    else:
        git(repo.path, "worktree", "add", "-b", branch, str(path), base)
    return path


def remove_worktree(repo: Repo, path: Path) -> None:
    if path.exists():
        git(repo.path, "worktree", "remove", "--force", str(path), check=False)
        shutil.rmtree(path, ignore_errors=True)
    git(repo.path, "worktree", "prune", check=False)


def author_branch(task: Task) -> str:
    return f"fox/{task.id}"


def qa_branch(task: Task) -> str:
    return f"fox/{task.id}-qa"


def verify_branch(task: Task) -> str:
    return f"fox/{task.id}-verify"


def verify_is_current(repo: Repo, task: Task, path: Path) -> bool:
    """The verify worktree already holds the author's head and QA's head (a relaunch in the same round)."""
    if worktree_branch(path) != verify_branch(task):
        return False
    heads = [author_branch(task)] + ([qa_branch(task)] if branch_exists(repo.path, qa_branch(task)) else [])
    return all(is_ancestor(repo.path, h, verify_branch(task)) for h in heads)


def build_verify_worktree(proj: Project, repo: Repo, task: Task) -> tuple[Path, str]:
    """Verify worktree: author branch + hidden QA tests merged. Returns (path, note).

    Rebuilt when the author or QA branch has new commits (a new round). Reused when it already
    contains both, so a relaunched QA session keeps the fixes of the previous attempt.
    """
    name = f"{task.id}-verify"
    path = wt_path(proj, name)
    if verify_is_current(repo, task, path):
        return path, "Fox reused the verify worktree of the previous attempt: it has the author and QA work merged."
    clear_path(repo, path)
    if branch_exists(repo.path, verify_branch(task)):
        git(repo.path, "branch", "-D", verify_branch(task))
    git(repo.path, "worktree", "add", "-b", verify_branch(task), str(path), author_branch(task))
    if not branch_exists(repo.path, qa_branch(task)):
        return path, "No QA branch exists. Write the tests in this worktree."
    proc = git(path, "-c", "user.name=fox", "-c", "user.email=fox@localhost",
               "merge", "--no-edit", qa_branch(task), check=False)
    if proc.returncode != 0:
        git(path, "merge", "--abort", check=False)
        return path, f"Fox could not merge {qa_branch(task)} automatically. Merge it yourself and resolve the conflict."
    return path, f"Fox merged {qa_branch(task)} into this worktree."


def commits_ahead(repo: Repo, branch: str) -> int:
    proc = git(repo.path, "rev-list", "--count", f"{base_ref(repo, fetch=False)}..{branch}", check=False)
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return 0


def changed_files(repo: Repo, branch: str) -> list[tuple[str, str]]:
    """(status, path) for branch vs merge-base with the newest target (origin/<target> if known)."""
    proc = git(repo.path, "diff", "--name-status", f"{base_ref(repo)}...{branch}", check=False)
    out: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            out.append((parts[0][:1], parts[-1]))
    return out


def added_lines(repo: Repo, branch: str) -> list[tuple[str, str]]:
    """(path, line) for every added line in branch vs merge-base with the newest target."""
    proc = git(repo.path, "diff", "-U0", f"{base_ref(repo)}...{branch}", check=False)
    out: list[tuple[str, str]] = []
    current = ""
    for line in proc.stdout.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("+") and not line.startswith("+++"):
            out.append((current, line[1:]))
    return out
