"""Read-only per-turn git diff snapshot and structured diff extraction.

Standard library only (invokes the `git` binary on PATH).
Snapshots use `git stash create`, which writes an unreferenced commit object
without touching any ref, stash list entry, index, or working-tree file.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from alnoe.cli.session import scrub_secrets

_HUNK_HEADER_RE = re.compile(r"^(@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@)")
_DIFF_GIT_RE = re.compile(r"^diff --git a/(.+) b/(.+)$")
_BINARY_SNIFF_BYTES = 8192


def _run_git(project_dir: Path, *args: str, text: bool = True) -> Optional[subprocess.CompletedProcess]:
    git_exe = shutil.which("git")
    if git_exe is None:
        return None
    try:
        return subprocess.run(
            [git_exe, "-c", "core.quotePath=false", *args],
            cwd=str(project_dir),
            capture_output=True,
            text=text,
            encoding="utf-8" if text else None,
            errors="replace" if text else None,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _list_untracked(project_dir: Path) -> List[str]:
    cp = _run_git(project_dir, "ls-files", "--others", "--exclude-standard", "-z")
    if cp is None or cp.returncode != 0 or not cp.stdout:
        return []
    return sorted(p for p in cp.stdout.split("\0") if p)


def snapshot(project_dir: Optional[str | Path]) -> Optional[Dict[str, Any]]:
    """Record the git working-tree state at the start of a turn without mutating refs/index/files."""
    if not project_dir:
        return None
    root = Path(project_dir)
    if not root.is_dir():
        return None

    inside = _run_git(root, "rev-parse", "--is-inside-work-tree")
    if inside is None or inside.returncode != 0 or inside.stdout.strip() != "true":
        return None

    stash = _run_git(root, "stash", "create")
    if stash is None or stash.returncode != 0:
        return None
    commit = stash.stdout.strip()
    if not commit:
        head = _run_git(root, "rev-parse", "HEAD")
        if head is None or head.returncode != 0:
            return None
        commit = head.stdout.strip()
    if not commit:
        return None

    return {
        "commit": commit,
        "untracked": _list_untracked(root),
    }


def _scrub_diff_line(line: str) -> str:
    if not line:
        return line
    prefix = line[0]
    if prefix in ("+", "-", " "):
        return prefix + scrub_secrets(line[1:])
    return scrub_secrets(line)


def _unquote_git_path(raw: str, prefix: str = "") -> str:
    """Decode a git diff header path: strip trailing TAB, C-unquote if quoted, strip a/ or b/."""
    value = raw.rstrip("\t")
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        inner = value[1:-1]
        buf = bytearray()
        i = 0
        n = len(inner)
        while i < n:
            ch = inner[i]
            if ch == "\\" and i + 1 < n:
                nxt = inner[i + 1]
                if nxt in "01234567" and i + 3 < n and all(c in "01234567" for c in inner[i + 1 : i + 4]):
                    buf.append(int(inner[i + 1 : i + 4], 8))
                    i += 4
                    continue
                escapes = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34}
                if nxt in escapes:
                    buf.append(escapes[nxt])
                    i += 2
                    continue
            buf.extend(ch.encode("utf-8"))
            i += 1
        value = buf.decode("utf-8", errors="replace")
    if prefix and value.startswith(prefix):
        value = value[len(prefix) :]
    return value


def _diff_name_status(root: Path, base_commit: str) -> List[Tuple[str, str]]:
    """Return exact (status_letter, path) pairs via NUL-delimited `git diff --name-status -z`."""
    cp = _run_git(root, "diff", "--name-status", "--no-renames", "-z", base_commit)
    if cp is None or cp.returncode != 0 or not cp.stdout:
        return []
    tokens = cp.stdout.split("\0")
    out: List[Tuple[str, str]] = []
    i = 0
    while i + 1 < len(tokens):
        status = tokens[i]
        path = tokens[i + 1]
        if status and path:
            out.append((status, path))
        i += 2
    return out


def _parse_unified_diff(raw_diff: str) -> List[Dict[str, Any]]:
    files: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    current_hunk: Optional[Dict[str, Any]] = None

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            m = _DIFF_GIT_RE.match(line)
            path = _unquote_git_path(m.group(2)) if m else _unquote_git_path(line[len("diff --git "):].strip())
            current = {
                "path": path,
                "status": "modified",
                "added": 0,
                "removed": 0,
                "binary": False,
                "hunks": [],
            }
            files.append(current)
            current_hunk = None
            continue

        if current is None:
            continue

        if current_hunk is None:
            if line.startswith("new file mode "):
                current["status"] = "added"
                continue
            if line.startswith("deleted file mode "):
                current["status"] = "deleted"
                continue
            if line.startswith("Binary files ") and line.endswith(" differ"):
                current["binary"] = True
                current["hunks"] = []
                continue
            if line.startswith("GIT binary patch"):
                current["binary"] = True
                current["hunks"] = []
                continue
            if line.startswith("+++ ") and line.rstrip("\t") != "+++ /dev/null":
                current["path"] = _unquote_git_path(line[4:], prefix="b/")
                continue
            if line.startswith("--- ") and current["status"] == "deleted" and line.rstrip("\t") != "--- /dev/null":
                current["path"] = _unquote_git_path(line[4:], prefix="a/")
                continue

        hm = _HUNK_HEADER_RE.match(line)
        if hm:
            current_hunk = {"header": hm.group(1), "lines": []}
            current["hunks"].append(current_hunk)
            continue

        if current_hunk is not None and not current["binary"]:
            if line.startswith("\\ No newline at end of file"):
                continue
            if line.startswith("+"):
                current["added"] += 1
                current_hunk["lines"].append(_scrub_diff_line(line))
            elif line.startswith("-"):
                current["removed"] += 1
                current_hunk["lines"].append(_scrub_diff_line(line))
            elif line.startswith(" "):
                current_hunk["lines"].append(_scrub_diff_line(line))

    return files


def _untracked_file_entry(root: Path, rel_path: str) -> Optional[Dict[str, Any]]:
    full = root / rel_path
    if not full.is_file():
        return None
    try:
        raw = full.read_bytes()
    except OSError:
        return None

    if b"\x00" in raw[:_BINARY_SNIFF_BYTES]:
        return {
            "path": rel_path,
            "status": "added",
            "added": 0,
            "removed": 0,
            "binary": True,
            "hunks": [],
        }

    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    hunks: List[Dict[str, Any]] = []
    if lines:
        hunks.append(
            {
                "header": f"@@ -0,0 +1,{len(lines)} @@",
                "lines": ["+" + scrub_secrets(l) for l in lines],
            }
        )
    return {
        "path": rel_path,
        "status": "added",
        "added": len(lines),
        "removed": 0,
        "binary": False,
        "hunks": hunks,
    }


def _apply_limits(
    all_files: List[Dict[str, Any]],
    *,
    max_files: int,
    max_lines: int,
) -> Tuple[List[Dict[str, Any]], bool]:
    kept_files: List[Dict[str, Any]] = []
    truncated = False
    lines_used = 0

    for entry in all_files:
        if len(kept_files) >= max_files:
            truncated = True
            break

        if entry["binary"] or not entry["hunks"]:
            kept_files.append(dict(entry))
            continue

        kept_hunks: List[Dict[str, Any]] = []
        for hunk in entry["hunks"]:
            remaining = max_lines - lines_used
            if remaining <= 0:
                truncated = True
                break
            h_lines = hunk["lines"]
            if len(h_lines) <= remaining:
                kept_hunks.append({"header": hunk["header"], "lines": list(h_lines)})
                lines_used += len(h_lines)
            else:
                kept_hunks.append({"header": hunk["header"], "lines": list(h_lines[:remaining])})
                lines_used += remaining
                truncated = True
                break

        if kept_hunks:
            kept_entry = dict(entry)
            kept_entry["hunks"] = kept_hunks
            kept_files.append(kept_entry)
        else:
            truncated = True
            break

    return kept_files, truncated


def turn_diff(
    project_dir: Optional[str | Path],
    base: Optional[Dict[str, Any]],
    *,
    max_files: int = 20,
    max_lines: int = 400,
) -> Optional[Dict[str, Any]]:
    """Return structured diff of changes since `base`, or `None` if nothing changed."""
    if not project_dir or not isinstance(base, dict) or not base.get("commit"):
        return None
    root = Path(project_dir)
    if not root.is_dir():
        return None

    cp = _run_git(
        root,
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-renames",
        "-U3",
        str(base["commit"]),
    )
    if cp is None or cp.returncode != 0:
        return None

    all_files = _parse_unified_diff(cp.stdout or "")
    name_status = _diff_name_status(root, str(base["commit"]))
    if len(name_status) == len(all_files):
        for entry, (_st, exact_path) in zip(all_files, name_status):
            entry["path"] = exact_path
    seen_paths = {f["path"] for f in all_files}
    base_untracked = set(base.get("untracked") or [])

    for rel_path in _list_untracked(root):
        if rel_path in base_untracked or rel_path in seen_paths:
            continue
        entry = _untracked_file_entry(root, rel_path)
        if entry is not None:
            all_files.append(entry)
            seen_paths.add(rel_path)

    if not all_files:
        return None

    total_added = sum(int(f["added"]) for f in all_files)
    total_removed = sum(int(f["removed"]) for f in all_files)
    kept_files, truncated = _apply_limits(all_files, max_files=max_files, max_lines=max_lines)

    return {
        "files": kept_files,
        "added": total_added,
        "removed": total_removed,
        "truncated": truncated,
    }
