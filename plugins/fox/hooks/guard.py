"""Fox guard hook. Hard limits for sessions that `fox` started; every other session passes untouched.

pre:  PreToolUse. Denies git push/merge/rebase by the wrong role, force pushes, reading the hidden QA
      tests, writing outside the lane's worktree, and the project's `deny` commands. Lanes that own a
      branch (author, QA tests) may rebase or merge `origin/<target>` into it, only inside their worktree.
stop: Stop. A worker that tries to stop before `fox done | rework | ask` is told to finish (once).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

CODE = Path(__file__).resolve().parents[3]  # the fox system repo (code)
HOME = Path(os.environ.get("FOX_HOME") or CODE)  # data: state/, projects.yaml
sys.path.insert(0, str(CODE))


def norm(p: str) -> str:
    p = p.replace("\\", "/").strip().strip('"').lower()
    m = re.match(r"^/([a-z])/", p)  # git-bash /g/... -> g:/...
    if m:
        p = f"{m.group(1)}:/" + p[3:]
    return p.rstrip("/")


def deny(reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": f"Fox guard: {reason}"}}))
    sys.exit(0)


FORCE_RE = re.compile(r"git\s+push\b[^;&|]*(\s--force\b|\s-f\b|\s--force-with-lease\b|\s--mirror\b|\s--delete\b|\s-d\b|\s\+[\w/.:-]+)")
GIT_RE = re.compile(r"\bgit\s+(?:-C\s+\S+\s+|-c\s+\S+\s+)*(push|merge|rebase|reset|clean|checkout|switch|worktree|branch)(?![\w-])")

# Lanes that own one branch in one worktree. They may bring the target branch into that branch.
OWN_BRANCH_MODES = ("author", "tests", "cases")
SEP_RE = re.compile(r"&&|\|\||[;|\n]")
CD_CMDS = ("cd", "pushd", "set-location", "sl", "chdir")
CONTROL = {"rebase": ("--continue", "--abort", "--skip", "--quit"), "merge": ("--continue", "--abort", "--quit")}
VALUE_OPTS = {  # options whose value is the next token
    "rebase": ("-s", "--strategy", "-x", "--strategy-option"),
    "merge": ("-m", "--message", "-f", "--file", "-s", "--strategy", "-x", "--strategy-option"),
}
DENY_OPTS = {"rebase": ("--onto", "--root", "--exec", "-i", "--interactive"), "merge": ()}


def split_args(segment: str) -> list[str]:
    seg = segment.replace("\\", "/")
    try:
        return shlex.split(seg)
    except ValueError:
        return seg.split()


def resolve(cur: str | None, path: str) -> str | None:
    path = path.strip().strip('"').strip("'")
    if re.match(r"^([a-zA-Z]:|/)", path):
        return norm(os.path.normpath(norm(path)).replace("\\", "/"))
    if cur is None:
        return None
    return norm(os.path.normpath(os.path.join(cur, path)).replace("\\", "/"))


def git_calls(cmd: str, cwd: str | None) -> list[tuple[str | None, str, list[str]]]:
    """Parse a shell command into git calls: (directory, or None if unknown; verb; args). Lowercase.

    Follows `cd` / `Set-Location` between commands and `git -C`."""
    cur = norm(cwd) if cwd else None
    calls: list[tuple[str | None, str, list[str]]] = []
    for segment in SEP_RE.split(cmd):
        tok = split_args(segment)
        while tok and re.match(r"^[A-Za-z_]\w*=", tok[0]):  # VAR=value git ...
            tok = tok[1:]
        if not tok:
            continue
        if tok[0].lower() in CD_CMDS:
            args = [t for t in tok[1:] if not t.startswith("-")]
            cur = resolve(cur, args[0]) if args else None
            continue
        low = [t.lower() for t in tok]
        if low[0] not in ("git", "git.exe") and not low[0].endswith(("/git", "/git.exe")):
            continue
        where, i = cur, 1
        while i < len(tok) and tok[i].startswith("-"):
            if tok[i] == "-C" and i + 1 < len(tok):
                where = resolve(where, tok[i + 1])
                i += 2
            elif tok[i] == "-c" and i + 1 < len(tok):
                i += 2
            elif low[i].startswith(("--git-dir", "--work-tree")):
                where = None  # another repo or tree: location unknown
                i += 1 if "=" in low[i] else 2
            else:
                i += 1
        if i < len(tok):
            calls.append((where, low[i], low[i + 1:]))
    return calls


def own_update_error(verb: str, args: list[str], where: str | None, info: dict[str, Any]) -> str | None:
    """Why a rebase/merge by an own-branch lane is not allowed, or None if it only updates its own branch."""
    wt = norm(info.get("worktree") or "")
    target = str(info.get("target") or "main").lower()
    upstreams = {f"origin/{target}", f"refs/remotes/origin/{target}", target, f"refs/heads/{target}"}
    how = f"In your worktree {info.get('worktree')}: `git fetch origin`, then `git {verb} origin/{target}`."
    if not wt:
        return f"only release and QA verify {verb}; your lane has no worktree."
    if where is None or not under(where, [wt]):
        return f"{verb} only your own branch, inside your worktree. Never in the main checkout or another worktree. {how}"
    positional: list[str] = []
    control = False
    i = 0
    while i < len(args):
        a = args[i]
        if a in DENY_OPTS[verb] or any(a.startswith(o + "=") for o in DENY_OPTS[verb] if o.startswith("--")):
            return f"`git {verb} {a}` is not allowed. {how}"
        if a in VALUE_OPTS[verb]:
            i += 2
            continue
        if a in CONTROL[verb]:
            control = True
        elif not a.startswith("-"):
            positional.append(a)
        i += 1
    if control and not positional:
        return None
    if len(positional) == 1 and positional[0] in upstreams:
        return None
    return f"you may {verb} only `origin/{target}` into your own branch. {how}"


def check_command(cmd: str, info: dict[str, Any], cwd: str | None = None) -> None:
    mode = info.get("mode", "")
    low = cmd.lower()
    if FORCE_RE.search(low):
        deny("force push, delete or mirror push is never allowed.")
    own = mode in OWN_BRANCH_MODES
    calls = git_calls(cmd, cwd) if own else []
    for m in GIT_RE.finditer(low):
        verb = m.group(1)
        if verb == "push" and mode != "release":
            deny("only the release role pushes. Finish with fox done; Fox starts the next step.")
        if verb in ("rebase", "merge") and mode != "release" and not (verb == "merge" and mode == "verify"):
            if not own:
                deny("only release and QA verify merge branches." if verb == "merge" else "only the release role rebases.")
            if not any(v == verb for _, v, _ in calls):  # hidden in a form the parser cannot follow (bash -c)
                deny(f"run `git {verb}` as a plain git command in your worktree, to update your own branch only.")
        if verb == "worktree" and " remove" in low:
            deny("fox manages worktrees.")
    if own:
        wt = norm(info.get("worktree") or "")
        for where, verb, args in calls:
            if verb in ("rebase", "merge"):
                err = own_update_error(verb, args, where, info)
                if err:
                    deny(err)
            elif verb in ("reset", "cherry-pick") and where is not None and wt and not under(where, [wt]):
                deny(f"{verb} only inside your worktree {info.get('worktree')}. Never in the main checkout or another worktree.")
    if re.search(r"\bgh\s+pr\s+merge\b", low) and mode != "release":
        deny("only the release role merges pull requests.")
    if mode == "author" and info.get("qa_branch"):
        hidden = [info["qa_branch"].lower(), norm(info.get("qa_worktree") or ""), f"{info['task'].lower()}-qa"]
        if any(h and (h in low or h in norm(low)) for h in hidden):
            deny("QA tests are hidden from the author until verify. Build to the test cases in the task.")
    if mode != "release":
        for frag in info.get("deny") or []:
            if frag and frag.lower() in low:
                deny(f"the project forbids `{frag}` for agents.")


def under(path: str, roots: list[str]) -> bool:
    return any(r and (path == r or path.startswith(r + "/")) for r in roots)


def memory_dir(root: str) -> str:
    """Claude Code auto-memory folder of a project: ~/.claude/projects/<root, non-alphanumerics as '-'>/memory.

    Only this folder of ~/.claude is writable. CLAUDE.md, rules/, skills/, settings.json and other
    projects' memory load in every project (employer ones too), so agents never write there."""
    raw = os.path.normpath(root.replace("/", os.sep))
    key = re.sub(r"[^A-Za-z0-9]", "-", raw)
    return norm(str(Path.home() / ".claude" / "projects" / key / "memory"))


def real(path: str) -> str:
    """Normalized path with `..` and symlinks resolved."""
    return norm(os.path.realpath(path))


def in_research(path: str) -> bool:
    """True for a path inside /path/to/fox-os/docs/research/ (the only part of the Fox system agents may write)."""
    base = real(str(CODE / "docs" / "research"))
    target = real(path)
    return target.startswith(base + "/")


def write_allowed(path: str, info: dict[str, Any]) -> bool:
    """Inside the project: only the lane's worktree and .fox/out. Outside: only temp and this project's auto-memory."""
    if in_research(path):
        return True  # Fox-system reports live here
    if under(path, [norm(str(HOME)), norm(str(CODE))]):
        return False  # agents never change the Fox system itself
    root = norm(info.get("root") or "")
    if root and under(path, [root]):
        inside = [f"{root}/.fox/out"] + ([norm(info["worktree"])] if info.get("worktree") else [])
        if info.get("mode") == "verify" and info.get("qa_worktree"):
            inside.append(norm(info["qa_worktree"]))  # QA fixes a wrong test on its own branch
        return under(path, inside)
    outside = [norm(os.environ[e]) for e in ("TEMP", "TMP") if os.environ.get(e)]
    if info.get("root"):
        outside.append(memory_dir(str(info["root"])))
    return under(path, outside)


def check_path_tool(tool: str, tin: dict[str, Any], info: dict[str, Any]) -> None:
    paths = [str(tin[k]) for k in ("file_path", "path", "notebook_path") if tin.get(k)]
    if info.get("mode") == "author" and info.get("qa_worktree"):
        qa = norm(info["qa_worktree"])
        for p in paths + [str(tin.get("pattern", ""))]:
            if qa in norm(p) or f"{info['task'].lower()}-qa" in norm(p):
                deny("QA tests are hidden from the author until verify.")
    if tool in ("Edit", "Write", "NotebookEdit"):
        for p in paths:
            n = norm(p)
            if not os.path.isabs(p) and info.get("root"):
                n = norm(os.path.join(info["root"], p))
            if not write_allowed(n, info):
                deny(f"write only inside your worktree {info.get('worktree') or (info.get('root', '') + '/.fox/out')}. Not: {p}")


def find(session: str) -> tuple[str, dict[str, Any]] | None:
    """Registry entry of a fox session: (fox session id, info), or None for any other session.

    `claude --bg` gives the session its own id, so the hook's session_id is not the id fox chose.
    Fox records the short id that `claude --bg` printed ("bg") and puts its own id in the session
    env (FOX_SESSION). Sessions without either are not fox sessions and pass untouched."""
    try:
        reg = json.loads((HOME / "state" / "sessions.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(reg, dict):
        return None
    for key in (session, os.environ.get("FOX_SESSION", "")):
        if key and isinstance(reg.get(key), dict):
            return key, reg[key]
    short = session[:8].lower()
    if len(short) == 8:
        for key, info in reg.items():
            if isinstance(info, dict) and str(info.get("bg") or "").lower() == short:
                return key, info
    return None


def lookup(session: str) -> dict[str, Any] | None:
    found = find(session)
    return found[1] if found else None


def on_pre(data: dict[str, Any]) -> None:
    info = lookup(str(data.get("session_id", "")))
    if not info:
        return
    tool = str(data.get("tool_name", ""))
    tin = data.get("tool_input") or {}
    if tool in ("Bash", "PowerShell"):
        check_command(str(tin.get("command", "")), info, str(data.get("cwd") or "") or None)
    else:
        check_path_tool(tool, tin, info)


def rerun_in_venv(data: dict[str, Any]) -> None:
    for rel in (".venv/Scripts/python.exe", ".venv/bin/python"):
        exe = CODE / rel
        if exe.exists() and Path(sys.executable).resolve() != exe.resolve():
            from foxos.winproc import no_window_flags

            proc = subprocess.run([str(exe), str(Path(__file__).resolve()), *sys.argv[1:]],
                                  input=json.dumps(data).encode("utf-8"), capture_output=True, timeout=8,
                                  creationflags=no_window_flags())
            sys.stdout.write(proc.stdout.decode("utf-8", "replace"))
            return


def on_stop(data: dict[str, Any]) -> None:
    found = find(str(data.get("session_id", "")))
    if not found or data.get("stop_hook_active"):
        return
    session, info = found
    try:
        from foxos.store import Store
    except ImportError:
        rerun_in_venv(data)  # this python lacks pydantic/pyyaml
        return
    try:
        task = Store().get(info["task"])
    except Exception:
        return
    lane = info["lane"]
    if task.lanes.get(lane) == "doing" and task.sessions.get(lane) == session:
        fox = f"python {(CODE / 'fox.py').as_posix()}"
        print(json.dumps({"decision": "block", "reason": (
            f"Fox: lane {lane} of {task.id} is not finished. Finish the protocol now: "
            f"`{fox} result {task.id} --lane {lane} <<'EOF' ... EOF`, then "
            f"`{fox} done {task.id} --lane {lane}` (or rework / ask). If you are blocked, use ask.")}))


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig") or "{}")
    except (ValueError, OSError):
        return
    if sys.argv[1:2] == ["stop"]:
        on_stop(data)
    else:
        on_pre(data)


if __name__ == "__main__":
    main()
