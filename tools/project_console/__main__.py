"""Allow launching via `python -m tools.project_console`."""

from tools.project_console.server import main

if __name__ == "__main__":
    raise SystemExit(main())
