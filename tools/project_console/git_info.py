"""Read-only Git repository inspection helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path


def _run_git(root_dir: Path, args: list[str], *, strip: bool = True) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        out = proc.stdout.strip() if strip else proc.stdout.rstrip("\r\n")
        return proc.returncode == 0, out
    except Exception as exc:
        return False, str(exc)


def get_git_summary(root_dir: Path) -> dict:
    """Return current branch, working tree changes, and last 10 commits."""
    ok_branch, branch = _run_git(root_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
    if not ok_branch:
        return {
            "available": False,
            "branch": "",
            "changed_files": [],
            "commits": [],
            "error": branch,
        }

    _, status_raw = _run_git(root_dir, ["status", "--porcelain"], strip=False)
    changed_files = []
    for line in status_raw.splitlines():
        if len(line) >= 4:
            code = line[:2].strip() or "?"
            path = line[3:].strip()
            changed_files.append({"status": code, "path": path})

    _, log_raw = _run_git(
        root_dir,
        ["log", "-n", "10", "--pretty=format:%h\t%ad\t%an\t%s", "--date=short"],
    )
    commits = []
    for line in log_raw.splitlines():
        parts = line.split("\t", 3)
        if len(parts) == 4:
            commits.append(
                {
                    "hash": parts[0],
                    "date": parts[1],
                    "author": parts[2],
                    "subject": parts[3],
                }
            )

    return {
        "available": True,
        "branch": branch,
        "clean": len(changed_files) == 0,
        "changed_count": len(changed_files),
        "changed_files": changed_files[:80],
        "commits": commits,
    }
