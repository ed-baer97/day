"""Configuration, ignore rules, and subsystem classification for Project RAG."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

IGNORE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".rag",
        ".cursor",
        ".vscode",
        ".idea",
        "tmp",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".next",
        ".mypy_cache",
    }
)

IGNORE_FILES: frozenset[str] = frozenset(
    {
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
    }
)

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".md",
        ".docx",
        ".yml",
        ".yaml",
        ".json",
        ".toml",
        ".ini",
        ".conf",
        ".service",
        ".timer",
        ".rules",
        ".sql",
        ".mako",
        ".sh",
        ".bat",
        ".example",
        ".css",
        ".html",
    }
)

EXACT_FILENAMES: frozenset[str] = frozenset(
    {
        "Dockerfile",
        "Dockerfile.web",
        "Makefile",
    }
)

# 512-token window. MiniLM-L12-v2 truncates at 128 and drops the tail of a code chunk.
DEFAULT_MODEL = "intfloat/multilingual-e5-large"


@dataclass(slots=True)
class RagConfig:
    """Runtime settings for indexing and querying the project repository."""

    root_dir: Path
    db_path: Path = field(default=Path())
    embedding_backend: str = "auto"
    embedding_model: str = DEFAULT_MODEL
    cache_dir: Path | None = None
    max_chunk_chars: int = 2000
    chunk_overlap_chars: int = 220
    max_file_bytes: int = 512_000

    def __post_init__(self) -> None:
        self.root_dir = Path(self.root_dir).resolve()
        if self.db_path == Path():
            self.db_path = self.root_dir / ".rag" / "index.db"
        else:
            self.db_path = Path(self.db_path).resolve()

    @classmethod
    def from_env(cls, root_dir: Path | str | None = None) -> RagConfig:
        """Build configuration from environment variables and defaults."""
        if root_dir is None:
            env_root = os.environ.get("PROJECT_RAG_ROOT")
            resolved_root = (
                Path(env_root).resolve()
                if env_root
                else Path(__file__).resolve().parents[2]
            )
        else:
            resolved_root = Path(root_dir).resolve()

        env_db = os.environ.get("PROJECT_RAG_DB")
        db_path = Path(env_db).resolve() if env_db else resolved_root / ".rag" / "index.db"

        env_cache = os.environ.get("PROJECT_RAG_CACHE_DIR")
        # Persistent model cache inside the (git-ignored) index folder: %TEMP% may be wiped by the OS.
        cache_dir = Path(env_cache).resolve() if env_cache else resolved_root / ".rag" / "models"

        backend = os.environ.get("PROJECT_RAG_EMBEDDER", "auto").strip().lower() or "auto"
        model = os.environ.get("PROJECT_RAG_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL

        return cls(
            root_dir=resolved_root,
            db_path=db_path,
            embedding_backend=backend,
            embedding_model=model,
            cache_dir=cache_dir,
        )


def classify_subsystem(rel_path: str) -> str:
    """Map a workspace-relative POSIX path to a logical subsystem name."""
    norm = rel_path.replace("\\", "/").lstrip("./")
    if norm.startswith("backend/"):
        return "backend"
    if norm.startswith("frontend/"):
        return "frontend"
    if norm.startswith("station-edge/"):
        return "station-edge"
    if norm.startswith("deploy/"):
        return "deploy"
    if norm.startswith("hardware/"):
        return "hardware"
    if norm.startswith("docs/adr/"):
        return "adr"
    if norm.startswith("docs/"):
        return "docs"
    if norm.startswith("tools/"):
        return "tools"
    if norm.startswith(".agents/"):
        return "agents"
    if "/" not in norm:
        return "root"
    return norm.split("/", 1)[0]


def is_test_path(rel_path: str) -> bool:
    """Return True if the file is a test or check module."""
    norm = rel_path.replace("\\", "/").lower()
    name = norm.rsplit("/", 1)[-1]
    if "/tests/" in norm or norm.startswith("tests/"):
        return True
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith((".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx", ".check.ts")):
        return True
    return False


def is_supported_file(rel_path: str) -> bool:
    """Return True if a workspace-relative path should be indexed."""
    norm = rel_path.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return False
    if any(part in IGNORE_DIRS for part in parts[:-1]):
        return False
    filename = parts[-1]
    if filename in IGNORE_FILES or filename.startswith("~$"):
        return False
    if filename in EXACT_FILENAMES:
        return True
    ext = Path(filename).suffix.lower()
    return ext in SUPPORTED_EXTENSIONS


def detect_language(rel_path: str) -> str:
    """Return a concise language/format label for a file."""
    name = Path(rel_path).name
    if name in EXACT_FILENAMES:
        return "docker" if name.startswith("Dockerfile") else "make"
    ext = Path(name).suffix.lower()
    mapping = {
        ".py": "python",
        ".ts": "typescript",
        ".tsx": "tsx",
        ".js": "javascript",
        ".jsx": "jsx",
        ".md": "markdown",
        ".docx": "docx",
        ".yml": "yaml",
        ".yaml": "yaml",
        ".json": "json",
        ".toml": "toml",
        ".ini": "ini",
        ".conf": "conf",
        ".service": "systemd",
        ".timer": "systemd",
        ".rules": "udev",
        ".sql": "sql",
        ".mako": "mako",
        ".sh": "shell",
        ".bat": "batch",
        ".example": "env",
        ".css": "css",
        ".html": "html",
    }
    return mapping.get(ext, "text")
