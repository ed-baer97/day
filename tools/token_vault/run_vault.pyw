"""Запуск GUI LPG Token Vault на Windows без консольного окна."""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.token_vault.gui import launch_gui  # noqa: E402

if __name__ == "__main__":
    launch_gui()
