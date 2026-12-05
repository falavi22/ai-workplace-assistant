"""Container health check: `python -m workplace_assistant.healthcheck api|ui` (exit code 0 = healthy)."""

import sys

import httpx

from workplace_assistant.config import load_settings


def main() -> int:
    s = load_settings()
    target = sys.argv[1] if len(sys.argv) > 1 else "api"
    url = (
        f"http://127.0.0.1:{s.api_bind_port}/health"
        if target == "api"
        else f"http://127.0.0.1:{s.ui_bind_port}/_stcore/health"
    )
    try:
        return 0 if httpx.get(url, timeout=4).status_code == 200 else 1
    except httpx.HTTPError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
