import datetime as dt
import json

import pytest
from pydantic import ValidationError

from workplace_assistant.config import load_settings
from workplace_assistant.services import actions, reports


def test_daily_summary_for_seed_day(conn):
    s = reports.daily_summary(conn, dt.date(2026, 12, 7))
    assert s["stats"]["meetings"] == 4 and s["stats"]["meeting_minutes"] == 150
    assert len(s["conflicts"]) == 1
    overdue = [t["title"] for t in s["overdue"]]
    assert overdue == ["Update warehouse safety checklist", "Approve November overtime report"]
    assert [t["title"] for t in s["due_today"]] == ["Send weekly KPI report"]
    assert "CONFLICT" in s["text"]


def test_savings_formula_is_transparent(conn, settings):
    assumptions = reports.load_assumptions(settings.data_dir / "savings_assumptions.json")
    before = reports.savings_estimate(conn, assumptions)
    expected_weekly = (
        sum(
            (a["manual_minutes"] - a["assisted_minutes"]) * a["weekly_volume"]
            for a in assumptions["activities"].values()
        )
        / 60
    )
    assert before["projected_weekly_hours"] == round(expected_weekly, 2)
    assert before["observed_saved_hours"] == 0
    a = actions.propose(conn, settings, "create_task", {"title": "x"}, "manual")
    actions.approve(conn, settings, a.id)
    with conn:
        actions.audit(conn, "email_analyzed", None)
    after = reports.savings_estimate(conn, assumptions)
    per = {r["activity"]: r for r in after["activities"]}
    assert per["task_capture"]["observed_units"] == 1 and per["email_analysis"]["observed_units"] == 1
    assert after["observed_saved_hours"] == round((1.0 + 2.0) / 60, 2)


def test_assumptions_are_validated(tmp_path):
    bad = {
        "currency": "EUR",
        "hourly_cost": 1,
        "working_weeks_per_year": 1,
        "activities": {
            "email_analysis": {
                "label": "x",
                "unit": "u",
                "manual_minutes": 1,
                "assisted_minutes": 5,
                "weekly_volume": 1,
            }
        },
    }
    p = tmp_path / "a.json"
    p.write_text(json.dumps(bad))
    with pytest.raises(ValueError, match="assisted_minutes"):
        reports.load_assumptions(p)


def test_settings_from_env():
    s = load_settings({"OLLAMA_MODEL": "qwen3:1.7b", "APP_TODAY": "", "API_BIND_PORT": "9000", "LOG_LEVEL": "debug"})
    assert s.ollama_model == "qwen3:1.7b" and s.app_today is None and s.api_bind_port == 9000
    assert s.log_level == "DEBUG" and s.today() == dt.date.today()


@pytest.mark.parametrize("env", [{"LOG_LEVEL": "loud"}, {"API_BIND_PORT": "0"}, {"OLLAMA_NUM_CTX": "100"}])
def test_invalid_settings_rejected(env):
    with pytest.raises(ValidationError):
        load_settings(env)
