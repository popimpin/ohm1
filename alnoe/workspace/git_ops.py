"""PC-side git operations for Ohm1 (Status, Commit, Push Preview, Push).

Standard library only (invokes `git` on PATH with non-interactive env).
Every text leaving this module passes `scrub_secrets`.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from alnoe.cli.session import scrub_secrets

_MAX_FILES = 200
_MAX_COMMITS = 20
_MAX_MESSAGE_CHARS = 2000
_MAX_ERROR_CHARS = 600
_PUSH_TIMEOUT_S = 120
_FORBIDDEN_PUSH_ARGS = {"--force", "-f", "--force-with-lease", "--mirror", "--all", "--tags", "--delete"}

_BRANCH_TRACK_RE = re.compile(r"^(.+?)\.\.\.([^\s]+)(?:\s+\[(.+)\])?$")
_AHEAD_RE = re.compile(r"ahead\s+(\d+)")
_BEHIND_RE = re.compile(r"behind\s+(\d+)")


def _err(code: str, message: str, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "ok": False,
        "error": code,
        "message": scrub_secrets(message).strip() or code,
    }
    out.update(extra)
    return out


def _tail_error(cp: Optional[subprocess.CompletedProcess], fallback: str) -> str:
    if cp is None:
        return scrub_secrets(fallback)[:_MAX_ERROR_CHARS]
    combined = ((cp.stderr or "") + "\n" + (cp.stdout or "")).strip()
    lines = [ln.strip() for ln in combined.splitlines() if ln.strip()]
    if not lines:
        return scrub_secrets(fallback)[:_MAX_ERROR_CHARS]
    tail = "\n".join(lines[-6:])
    cleaned = scrub_secrets(tail).strip()
    if len(cleaned) > _MAX_ERROR_CHARS:
        cleaned = cleaned[-_MAX_ERROR_CHARS:]
    return cleaned


def _git_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    return env


def _run_git(
    project_dir: Path,
    *args: str,
    text: bool = True,
    timeout: int = 30,
) -> Optional[subprocess.CompletedProcess]:
    git_exe = shutil.which("git")
    if git_exe is None:
        return None
    try:
        return subprocess.run(
            [git_exe, "-c", "core.quotePath=false", *args],
            cwd=str(project_dir),
            env=_git_env(),
            capture_output=True,
            text=text,
            encoding="utf-8" if text else None,
            errors="replace" if text else None,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _check_repo(project_dir: Optional[str | Path]) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
    if not project_dir:
        return None, _err("no_project", "No project folder is set in Ohm1.")
    root = Path(project_dir)
    if not root.is_dir():
        return None, _err("no_project", "The configured project folder does not exist.")
    if shutil.which("git") is None:
        return None, _err("git_missing", "git is not installed or not on PATH on this PC.")
    inside = _run_git(root, "rev-parse", "--is-inside-work-tree")
    if inside is None or inside.returncode != 0 or inside.stdout.strip() != "true":
        return None, _err("not_a_repo", "The project folder is not a git repository.")
    return root, None


def _head_sha(root: Path) -> str:
    cp = _run_git(root, "rev-parse", "--verify", "HEAD")
    if cp is not None and cp.returncode == 0 and cp.stdout.strip():
        return cp.stdout.strip()
    return "none"


def _current_branch(root: Path) -> Optional[str]:
    cp = _run_git(root, "symbolic-ref", "--short", "-q", "HEAD")
    if cp is not None and cp.returncode == 0 and cp.stdout.strip():
        return cp.stdout.strip()
    return None


def _map_porcelain_status(xy: str) -> str:
    if xy == "??":
        return "untracked"
    if xy in ("UU", "AA", "DD", "AU", "UA", "DU", "UD"):
        return "conflict"
    if "R" in xy:
        return "renamed"
    if "A" in xy:
        return "added"
    if "D" in xy:
        return "deleted"
    return "modified"


def _parse_branch_header(header: str) -> Tuple[Optional[str], Optional[str], int, int]:
    body = header[3:] if header.startswith("## ") else header
    if body.startswith("HEAD (no branch)"):
        return None, None, 0, 0
    if body.startswith("No commits yet on "):
        return body[len("No commits yet on "):].strip(), None, 0, 0
    if body.startswith("Initial commit on "):
        return body[len("Initial commit on "):].strip(), None, 0, 0
    m = _BRANCH_TRACK_RE.match(body)
    if not m:
        return body.strip() or None, None, 0, 0
    branch = m.group(1).strip()
    upstream = m.group(2).strip()
    bracket = m.group(3) or ""
    ahead = int(_AHEAD_RE.search(bracket).group(1)) if _AHEAD_RE.search(bracket) else 0
    behind = int(_BEHIND_RE.search(bracket).group(1)) if _BEHIND_RE.search(bracket) else 0
    return branch, upstream, ahead, behind


def _file_digest(root: Path, rel_path: str) -> str:
    target = root / rel_path
    try:
        if target.is_symlink():
            return "symlink:" + os.readlink(target)
        if target.is_file():
            return hashlib.sha256(target.read_bytes()).hexdigest()
    except OSError:
        pass
    return "deleted"


def _collect_status(root: Path) -> Tuple[Optional[Dict[str, Any]], int, Optional[Dict[str, Any]]]:
    cp = _run_git(root, "status", "--porcelain=v1", "-z", "-b", "--untracked-files=all")
    if cp is None or cp.returncode != 0:
        return None, 0, _err("git_failed", _tail_error(cp, "git status failed."))

    raw_porcelain = cp.stdout or ""
    parts = raw_porcelain.split("\0")
    branch: Optional[str] = None
    upstream: Optional[str] = None
    ahead = 0
    behind = 0

    idx = 0
    if parts and parts[0].startswith("## "):
        branch, upstream, ahead, behind = _parse_branch_header(parts[0])
        idx = 1

    all_files: List[Dict[str, str]] = []
    while idx < len(parts):
        entry = parts[idx]
        idx += 1
        if not entry:
            continue
        xy = entry[:2]
        path = entry[3:]
        if "R" in xy or "C" in xy:
            if idx < len(parts):
                idx += 1  # consume original path in -z rename/copy record
        # "_raw" is the real path, used only for the token below; the phone sees the scrubbed one. Hashing the
        # scrubbed path read a file that does not exist, so edits to a key-looking file name went unnoticed.
        all_files.append({"path": scrub_secrets(path), "status": _map_porcelain_status(xy), "_raw": path})

    all_files.sort(key=lambda item: item["path"])

    h = hashlib.sha256()
    h.update(_head_sha(root).encode("utf-8"))
    h.update(b"\0")
    h.update(raw_porcelain.encode("utf-8", errors="replace"))
    for item in all_files:
        h.update(b"\0")
        h.update(item["_raw"].encode("utf-8", errors="replace"))
        h.update(b"\0")
        h.update(_file_digest(root, item["_raw"]).encode("utf-8"))

    all_files = [{"path": item["path"], "status": item["status"]} for item in all_files]
    listed = all_files[:_MAX_FILES]
    more_files = max(0, len(all_files) - _MAX_FILES)
    res = {
        "ok": True,
        "branch": branch,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
        "files": listed,
        "more_files": more_files,
        "clean": len(all_files) == 0,
        "token": h.hexdigest(),
    }
    return res, len(all_files), None


def status(project_dir: Optional[str | Path]) -> Dict[str, Any]:
    root, err = _check_repo(project_dir)
    if err is not None or root is None:
        return err  # type: ignore[return-value]
    st, _, st_err = _collect_status(root)
    if st_err is not None or st is None:
        return st_err  # type: ignore[return-value]
    return st


def commit(project_dir: Optional[str | Path], message: str, expect: str) -> Dict[str, Any]:
    root, err = _check_repo(project_dir)
    if err is not None or root is None:
        return err  # type: ignore[return-value]

    msg = str(message or "").strip()
    if not msg:
        return _err("empty_message", "Enter a commit message first.")
    if len(msg) > _MAX_MESSAGE_CHARS:
        msg = msg[:_MAX_MESSAGE_CHARS]

    if _current_branch(root) is None:
        return _err("detached", "HEAD is detached — switch to a branch on the PC before committing.")

    st, total_files, st_err = _collect_status(root)
    if st_err is not None or st is None:
        return st_err  # type: ignore[return-value]
    if st["clean"]:
        return _err("nothing_to_commit", "Working tree is clean — nothing to commit.")
    if st["token"] != str(expect or ""):
        return _err("changed", "Files changed since you looked — review the new list.", status=st)

    add_cp = _run_git(root, "add", "-A")
    if add_cp is None or add_cp.returncode != 0:
        return _err("git_failed", _tail_error(add_cp, "git add failed."))

    commit_cp = _run_git(root, "commit", "-m", msg)
    if commit_cp is None or commit_cp.returncode != 0:
        detail = _tail_error(commit_cp, "git commit failed.")
        return _err("git_failed", f"{detail} (Staged changes were kept in the index.)")

    head_cp = _run_git(root, "rev-parse", "HEAD")
    subj_cp = _run_git(root, "log", "-1", "--format=%s")
    full_sha = head_cp.stdout.strip() if head_cp and head_cp.returncode == 0 else ""
    subject = scrub_secrets(subj_cp.stdout.strip() if subj_cp and subj_cp.returncode == 0 else msg.splitlines()[0])
    return {
        "ok": True,
        "commit": full_sha,
        "short": full_sha[:7],
        "subject": subject,
        "files": total_files,
    }


def _read_commits(root: Path, *rev_args: str) -> Tuple[List[Dict[str, str]], int, Optional[Dict[str, Any]]]:
    cp = _run_git(root, "log", *rev_args, "--format=%h%x00%s")
    if cp is None or cp.returncode != 0:
        return [], 0, _err("git_failed", _tail_error(cp, "git log failed."))
    commits: List[Dict[str, str]] = []
    for line in (cp.stdout or "").splitlines():
        if not line.strip():
            continue
        short, _, subj = line.partition("\0")
        commits.append({"short": short.strip(), "subject": scrub_secrets(subj.strip())})
    return commits[:_MAX_COMMITS], max(0, len(commits) - _MAX_COMMITS), None


def push_preview(project_dir: Optional[str | Path]) -> Dict[str, Any]:
    root, err = _check_repo(project_dir)
    if err is not None or root is None:
        return err  # type: ignore[return-value]

    branch = _current_branch(root)
    if branch is None:
        return _err("detached", "HEAD is detached — switch to a branch on the PC before pushing.")

    head = _head_sha(root)
    if head == "none":
        return _err("nothing_to_push", "No commits on this branch yet.")

    up_cp = _run_git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    upstream: Optional[str] = up_cp.stdout.strip() if up_cp is not None and up_cp.returncode == 0 and up_cp.stdout.strip() else None

    if upstream:
        rem_cp = _run_git(root, "config", "--get", f"branch.{branch}.remote")
        remote = rem_cp.stdout.strip() if rem_cp and rem_cp.returncode == 0 and rem_cp.stdout.strip() else upstream.split("/", 1)[0]
        command = ["git", "push", remote, branch]
        commits, more_commits, log_err = _read_commits(root, f"{upstream}..HEAD")
        if log_err is not None:
            return log_err
    else:
        rem_list_cp = _run_git(root, "remote")
        if rem_list_cp is None or rem_list_cp.returncode != 0:
            return _err("git_failed", _tail_error(rem_list_cp, "git remote failed."))
        remotes = [r.strip() for r in (rem_list_cp.stdout or "").splitlines() if r.strip()]
        if not remotes:
            return _err("no_remote", "No git remote is configured for this repository.")
        if "origin" in remotes:
            remote = "origin"
        elif len(remotes) == 1:
            remote = remotes[0]
        else:
            return _err("no_remote", f"Multiple remotes exist ({', '.join(remotes)}) and none is 'origin'.")
        command = ["git", "push", "-u", remote, branch]
        commits, more_commits, log_err = _read_commits(root, "HEAD", "--not", "--remotes")
        if log_err is not None:
            return log_err

    if not commits:
        return _err("nothing_to_push", "Nothing to push — branch is already up to date.")

    command_text = " ".join(command)
    tok_src = "\0".join([branch, remote, upstream or "", head, command_text]).encode("utf-8")
    token = hashlib.sha256(tok_src).hexdigest()
    return {
        "ok": True,
        "branch": branch,
        "remote": remote,
        "upstream": upstream,
        "command": command,
        "command_text": scrub_secrets(command_text),
        "commits": commits,
        "more_commits": more_commits,
        "token": token,
    }


def push(project_dir: Optional[str | Path], expect: str) -> Dict[str, Any]:
    root, err = _check_repo(project_dir)
    if err is not None or root is None:
        return err  # type: ignore[return-value]

    preview = push_preview(root)
    if not preview.get("ok"):
        return preview
    if preview["token"] != str(expect or ""):
        return _err("changed", "Something changed since the preview — check it again.", preview=preview)

    cmd = list(preview["command"])
    for arg in cmd[1:]:
        if arg in _FORBIDDEN_PUSH_ARGS or arg.startswith("+"):
            return _err("git_failed", "Refusing unsafe push flag.")

    cp = _run_git(root, *cmd[1:], timeout=_PUSH_TIMEOUT_S)
    if cp is None or cp.returncode != 0:
        return _err("git_failed", _tail_error(cp, "git push failed."))

    pushed_count = len(preview["commits"]) + int(preview.get("more_commits") or 0)
    output = _tail_error(cp, f"Pushed {pushed_count} commit(s).")
    return {
        "ok": True,
        "command_text": preview["command_text"],
        "pushed": pushed_count,
        "output": output,
    }
