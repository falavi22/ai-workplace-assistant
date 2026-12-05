"""Live smoke tests against a real Ollama (run with: pytest -m live). Excluded from CI."""

import pytest
from fastapi.testclient import TestClient

from workplace_assistant.agent.client import ollama_status
from workplace_assistant.api.main import create_app
from workplace_assistant.config import load_settings

pytestmark = pytest.mark.live


@pytest.fixture
def live_api(settings):
    env = load_settings()
    s = settings.model_copy(
        update={
            "ollama_host": env.ollama_host,
            "ollama_model": env.ollama_model,
            "ollama_timeout_s": env.ollama_timeout_s,
        }
    )
    if not ollama_status(s)["model_available"]:
        pytest.skip(f"model {s.ollama_model} not available at {s.ollama_host}")
    with TestClient(create_app(s)) as client:
        yield client


def test_live_email_extraction(live_api):
    r = live_api.post("/emails/e-001/analyze")
    assert r.status_code == 200
    titles = " ".join(t["title"].lower() for t in r.json()["analysis"]["tasks"])
    assert "budget" in titles


def test_live_assistant_does_not_mutate_without_approval(live_api):
    before = len(live_api.get("/tasks").json())
    r = live_api.post("/assistant/chat", json={"message": "Create a task 'Order new pallets', high priority."})
    assert r.status_code == 200
    assert len(live_api.get("/tasks").json()) == before
