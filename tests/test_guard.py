from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from conftest import ROOT

GUARD = ROOT / "plugins" / "fox" / "hooks" / "guard.py"


def run_guard(home: Path, event: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    import os

    proc = subprocess.run([sys.executable, str(GUARD), event], input=json.dumps(payload), capture_output=True,
                          text=True, env={**os.environ, "FOX_HOME": str(home)}, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout) if proc.stdout.strip() else None


@pytest.fixture()
def reg(home: Path) -> dict[str, Any]:
    root = (home.parent / "demo").as_posix()
    data = {
        "s-dev": {"task": "DEMO-1", "lane": "developer", "mode": "author", "root": root,
                  "worktree": f"{root}/.fox/wt/DEMO-1", "qa_worktree": f"{root}/.fox/wt/DEMO-1-qa",
                  "qa_branch": "fox/DEMO-1-qa", "deny": ["host-cli up"], "started": "2099-01-01T00:00:00"},
        "s-rel": {"task": "DEMO-1", "lane": "release", "mode": "release", "root": root,
                  "worktree": f"{root}/.fox/wt/DEMO-1-verify", "deny": ["host-cli up"], "started": "2099-01-01T00:00:00"},
        "s-qa": {"task": "DEMO-1", "lane": "qa", "mode": "verify", "root": root,
                 "worktree": f"{root}/.fox/wt/DEMO-1-verify", "deny": [], "started": "2099-01-01T00:00:00"},
    }
    (home / "state").mkdir(exist_ok=True)
    (home / "state" / "sessions.json").write_text(json.dumps(data), encoding="utf-8")
    return data


def bash(session: str, command: str) -> dict[str, Any]:
    return {"session_id": session, "tool_name": "Bash", "tool_input": {"command": command}, "hook_event_name": "PreToolUse"}


def denied(out: dict[str, Any] | None) -> bool:
    return bool(out) and out["hookSpecificOutput"]["permissionDecision"] == "deny"  # type: ignore[index]


def test_unknown_session_passes(home: Path, reg: dict[str, Any]) -> None:
    assert run_guard(home, "pre", bash("someone-else", "git push --force origin main")) is None


@pytest.mark.parametrize("session,cmd,blocked", [
    ("s-dev", "git push origin fox/DEMO-1", True),
    ("s-dev", "git -C D:/x push origin HEAD:main", True),
    ("s-dev", "git rebase main", True),
    ("s-dev", "git merge main", True),
    ("s-dev", "git commit -am feat && git status", False),
    ("s-dev", "git show fox/DEMO-1-qa:tests/e2e.py", True),
    ("s-dev", "cat ../DEMO-1-qa/tests/e2e.py", True),
    ("s-dev", "host-cli up --service web", True),
    ("s-dev", "gh pr merge 12", True),
    ("s-rel", "git push origin fox/DEMO-1-verify:main", False),
    ("s-rel", "git push --force origin main", True),
    ("s-rel", "git push origin +HEAD:main", True),
    ("s-rel", "git push origin --delete main", True),
    ("s-rel", "host-cli up", False),
    ("s-qa", "git merge --no-edit fox/DEMO-1-qa", False),
    ("s-qa", "git push origin main", True),
])
def test_bash_rules(home: Path, reg: dict[str, Any], session: str, cmd: str, blocked: bool) -> None:
    assert denied(run_guard(home, "pre", bash(session, cmd))) is blocked


def test_path_rules(home: Path, reg: dict[str, Any]) -> None:
    root = reg["s-dev"]["root"]

    def tool(name: str, **tin: str) -> dict[str, Any]:
        return {"session_id": "s-dev", "tool_name": name, "tool_input": tin}

    assert denied(run_guard(home, "pre", tool("Read", file_path=f"{root}/.fox/wt/DEMO-1-qa/tests/e2e.py")))
    assert denied(run_guard(home, "pre", tool("Grep", pattern="x", path=f"{root}/.fox/wt/DEMO-1-qa")))
    assert not denied(run_guard(home, "pre", tool("Read", file_path=f"{root}/app.py")))
    assert denied(run_guard(home, "pre", tool("Edit", file_path=f"{root}/app.py")))
    assert not denied(run_guard(home, "pre", tool("Edit", file_path=f"{root}/.fox/wt/DEMO-1/app.py")))
    assert not denied(run_guard(home, "pre", tool("Write", file_path=f"{root}/.fox/out/DEMO-1-shot.png")))


def test_stop_guard(home: Path, reg: dict[str, Any]) -> None:
    import yaml as _y  # noqa: F401
    from foxos import flow
    from foxos.store import Store

    flow.add_tasks(Store(), "demo", flow.parse_new_tasks([{
        "title": "Some task", "role": "developer", "goal": "Do a thing that matters.", "done_when": ["x"], "qa": False}]))
    store = Store()
    t = store.get("DEMO-1")
    t.lanes["developer"] = "doing"
    t.sessions["developer"] = "s-dev"
    store.save(t)
    out = run_guard(home, "stop", {"session_id": "s-dev", "stop_hook_active": False})
    assert out and out["decision"] == "block" and "done DEMO-1 --lane developer" in out["reason"]
    assert run_guard(home, "stop", {"session_id": "s-dev", "stop_hook_active": True}) is None
    t.lanes["developer"] = "done"
    store.save(t)
    assert run_guard(home, "stop", {"session_id": "s-dev"}) is None


def test_write_outside_project(home: Path, reg: dict[str, Any], tmp_path: Path) -> None:
    def write(p: str) -> dict[str, Any]:
        return {"session_id": "s-dev", "tool_name": "Write", "tool_input": {"file_path": p}}

    assert denied(run_guard(home, "pre", write("D:/some-other-project/README.md")))
    assert denied(run_guard(home, "pre", write(f"{home.as_posix()}/plugins/fox/agents/developer.md")))
    claude = Path.home() / ".claude"
    key = "".join(c if c.isascii() and c.isalnum() else "-" for c in str(Path(reg["s-dev"]["root"])))
    assert not denied(run_guard(home, "pre", write(str(claude / "projects" / key / "memory" / "m.md"))))
    # ~/.claude loads in every project (employer ones too): no global instructions, rules, skills,
    # settings or another project's memory.
    for p in ("CLAUDE.md", "rules/x.md", "skills/x/SKILL.md", "settings.json", "agents/x.md",
              "projects/D--other/memory/m.md", f"projects/{key}/settings.json"):
        assert denied(run_guard(home, "pre", write(str(claude / p)))), p


def test_windows_paths(home: Path, reg: dict[str, Any]) -> None:
    root = reg["s-dev"]["root"]
    win = f"{root}/app.py".replace("/", chr(92))
    out = run_guard(home, "pre", {"session_id": "s-dev", "tool_name": "Write", "tool_input": {"file_path": win}})
    assert denied(out)
    ok = f"{root}/.fox/wt/DEMO-1/app.py".replace("/", chr(92))
    assert not denied(run_guard(home, "pre", {"session_id": "s-dev", "tool_name": "Write", "tool_input": {"file_path": ok}}))


def test_shim_resolution(tmp_path: Path) -> None:
    from foxos.sched import resolve_shim

    exe = tmp_path / "node_modules" / "pkg" / "bin" / "claude.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    bs = chr(92)
    shim = tmp_path / "claude.cmd"
    shim.write_text(f'@echo off\n"%dp0%{bs}node_modules{bs}pkg{bs}bin{bs}claude.exe"   %*\n', encoding="utf-8")
    assert resolve_shim(shim) == str(exe)


@pytest.fixture()
def own(home: Path, reg: dict[str, Any]) -> dict[str, Any]:
    """Author and QA-tests sessions with a target branch (registry written by fox with `target`)."""
    root = reg["s-dev"]["root"]
    reg["s-dev"]["target"] = "main"
    reg["s-tests"] = {"task": "DEMO-1", "lane": "qa", "mode": "tests", "root": root, "target": "main",
                      "worktree": f"{root}/.fox/wt/DEMO-1-qa", "deny": [], "started": "2099-01-01T00:00:00"}
    reg["s-old"] = {k: v for k, v in reg["s-dev"].items() if k != "target"}  # entry from before `target`
    (home / "state" / "sessions.json").write_text(json.dumps(reg), encoding="utf-8")
    return reg


def bash_in(session: str, command: str, cwd: str) -> dict[str, Any]:
    return {**bash(session, command), "cwd": cwd}


@pytest.mark.parametrize("session,cmd,where,blocked", [
    ("s-dev", "git fetch origin && git rebase origin/main", "wt", False),
    ("s-dev", "git rebase --continue", "wt", False),
    ("s-dev", "GIT_EDITOR=true git rebase --continue", "wt", False),
    ("s-dev", "git rebase --abort; git status", "wt", False),
    ("s-dev", "git -c core.editor=true rebase --skip", "wt", False),
    ("s-dev", "git merge origin/main", "wt", False),
    ("s-dev", "git merge --no-ff -m 'Merge origin/main' origin/main", "wt", False),
    ("s-dev", "git merge --abort", "wt", False),
    ("s-dev", "git merge-base HEAD origin/main", "root", False),
    ("s-dev", "git cherry-pick abc123", "wt", False),
    ("s-dev", "git reset --hard origin/main", "wt", False),
    ("s-dev", "git rebase origin/main", "wt/src", False),
    ("s-old", "git rebase origin/main", "wt", False),
    ("s-tests", "git rebase origin/main", "qa", False),
    ("s-dev", "git rebase origin/main", "root", True),
    ("s-dev", "git rebase origin/main", None, True),
    ("s-dev", "git rebase origin/develop", "wt", True),
    ("s-dev", "git rebase origin/main fox/DEMO-2", "wt", True),
    ("s-dev", "git rebase --onto origin/main HEAD~3", "wt", True),
    ("s-dev", "git rebase", "wt", True),
    ("s-dev", "git merge fox/DEMO-2", "wt", True),
    ("s-dev", "git merge origin/main fox/DEMO-2", "wt", True),
    ("s-dev", "git merge fox/DEMO-1-qa", "wt", True),
    ("s-dev", "git rebase origin/main && git push origin fox/DEMO-1", "wt", True),
    ("s-dev", "git push --force origin fox/DEMO-1", "wt", True),
    ("s-dev", "cd .. && git rebase origin/main", "wt", True),
    ("s-dev", "cd {root} && git merge origin/main", "wt", True),
    ("s-dev", "cd {wt} && git merge origin/main", "root", False),
    ("s-dev", "git -C {root} rebase origin/main", "wt", True),
    ("s-dev", "git -C {wt} rebase origin/main", "root", False),
    ("s-dev", "git -C {root}/.fox/wt/DEMO-2 rebase origin/main", "wt", True),
    ("s-dev", "bash -c 'git rebase origin/main'", "wt", True),
    ("s-dev", "git reset --hard origin/main", "root", True),
    ("s-dev", "git -C {root} cherry-pick abc123", "wt", True),
    ("s-dev", "host-cli up", "wt", True),
    ("s-qa", "git rebase origin/main", "wt", True),
    ("s-rel", "git rebase origin/main", "wt", False),
])
def test_own_branch_update(home: Path, own: dict[str, Any], session: str, cmd: str, where: str | None,
                           blocked: bool) -> None:
    root = own["s-dev"]["root"]
    wt = own["s-dev"]["worktree"]
    cwd = {"wt": wt, "wt/src": f"{wt}/src", "qa": own["s-tests"]["worktree"], "root": root, None: None}[where]
    payload = bash(session, cmd.format(root=root, wt=wt))
    if cwd:
        payload["cwd"] = cwd.replace("/", chr(92))  # Claude Code on Windows sends backslash paths
    assert denied(run_guard(home, "pre", payload)) is blocked


def test_author_rebases_own_branch_with_real_git(home: Path, project_dir: Path) -> None:
    """Release sends rework 'rebase on origin/main'. The author does it in its worktree; main is untouched."""
    from conftest import git

    origin = home.parent / "origin.git"
    git(home.parent, "init", "-q", "--bare", str(origin))
    git(project_dir, "remote", "add", "origin", str(origin))
    git(project_dir, "push", "-q", "origin", "main")
    wt = project_dir / ".fox" / "wt" / "DEMO-1"
    git(project_dir, "worktree", "add", "-q", "-b", "fox/DEMO-1", str(wt), "main")
    (wt / "feature.py").write_text("y = 2\n", encoding="utf-8")
    git(wt, "add", "feature.py")
    git(wt, "commit", "-qm", "feature")
    other = home.parent / "other"
    git(home.parent, "clone", "-q", str(origin), str(other))
    (other / "app.py").write_text("x = 3\n", encoding="utf-8")
    git(other, "commit", "-qam", "newer main")
    git(other, "push", "-q", "origin", "main")
    main_before = git(project_dir, "rev-parse", "main")

    reg = {"s-dev": {"task": "DEMO-1", "lane": "developer", "mode": "author", "root": project_dir.as_posix(),
                     "worktree": wt.as_posix(), "target": "main", "deny": [], "started": "2099-01-01T00:00:00"}}
    (home / "state").mkdir(exist_ok=True)
    (home / "state" / "sessions.json").write_text(json.dumps(reg), encoding="utf-8")

    cmds = ["git fetch origin", "git rebase origin/main"]
    for c in cmds:
        assert not denied(run_guard(home, "pre", bash_in("s-dev", c, str(wt))))
    assert denied(run_guard(home, "pre", bash_in("s-dev", "git rebase origin/main", str(project_dir))))
    git(wt, "fetch", "-q", "origin")
    git(wt, "rebase", "-q", "origin/main")
    assert git(wt, "merge-base", "--is-ancestor", "origin/main", "HEAD") == ""
    assert (wt / "app.py").read_text(encoding="utf-8") == "x = 3\n"
    assert git(project_dir, "rev-parse", "main") == main_before


def test_write_research_folder(home: Path, reg: dict[str, Any]) -> None:
    def write(p: str) -> dict[str, Any]:
        return {"session_id": "s-dev", "tool_name": "Write", "tool_input": {"file_path": p}}

    code = ROOT.as_posix()
    assert not denied(run_guard(home, "pre", write(f"{code}/docs/research/new-report.md")))
    assert not denied(run_guard(home, "pre", write(f"{code}/docs/research/sub/new-report.md")))
    assert not denied(run_guard(home, "pre", write(f"{code.upper()}/DOCS/Research/x.md")))
    for p in ("docs/other/x.md", "docs/DESIGN.md", "plugins/fox/agents/x.md", "foxos/x.py", "docs/research/../x.md",
              "docs/research/../../foxos/x.py", "docs/research-evil/x.md", "docs/research", "x.md"):
        assert denied(run_guard(home, "pre", write(f"{code}/{p}"))), p
    assert denied(run_guard(home, "pre", write(f"{code}/docs/research/..\\x.md")))
    assert run_guard(home, "pre", {**write(f"{code}/foxos/x.py"), "session_id": "someone-else"}) is None
