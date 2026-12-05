"""Launch the Streamlit UI with host/port from the environment (UI_BIND_HOST, UI_BIND_PORT)."""

import os
import sys
from pathlib import Path

from workplace_assistant.config import load_settings

s = load_settings()
app = Path(__file__).with_name("app.py")
os.execvp(
    sys.executable,
    [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(app),
        "--server.address",
        s.ui_bind_host,
        "--server.port",
        str(s.ui_bind_port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
    ],
)
