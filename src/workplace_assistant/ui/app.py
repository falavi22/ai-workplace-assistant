"""Streamlit UI. Talks only to the REST API (never to the database or the model directly)."""

from __future__ import annotations

import datetime as dt
from typing import Any

import httpx
import pandas as pd
import streamlit as st

from workplace_assistant.config import load_settings

API = load_settings().api_url.rstrip("/")
LLM_TIMEOUT = 600.0

st.set_page_config(page_title="AI Workplace Assistant", page_icon="🗂️", layout="wide")


# ---------------- API helpers ----------------


def api(method: str, path: str, *, timeout: float = 30.0, **kwargs: Any) -> Any:
    try:
        r = httpx.request(method, f"{API}{path}", timeout=timeout, **kwargs)
    except httpx.HTTPError as exc:
        st.error(f"API not reachable at {API} ({type(exc).__name__}).")
        st.stop()
    if r.status_code >= 400:
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        detail = body.get("detail", r.text)
        st.error(f"{detail}" + ("".join(f"\n- {e}" for e in body.get("errors", [])) if body.get("errors") else ""))
        return None
    return r.json()


def llm_call(label: str, method: str, path: str, **kwargs: Any) -> Any:
    with st.spinner(f"{label} (local CPU model, this can take up to a minute)..."):
        return api(method, path, timeout=LLM_TIMEOUT, **kwargs)


def health() -> dict[str, Any]:
    h = api("GET", "/health") or {}
    if h.get("status") != "ok":
        o = h.get("ollama", {})
        st.warning(
            f"Model `{o.get('model')}` is not available (Ollama reachable: {o.get('reachable')}). "
            "AI features will fail until the model is pulled; everything else works."
        )
    return h


def status_badge(status: str) -> str:
    return {
        "pending": "🟡 pending",
        "executed": "🟢 executed",
        "rejected": "⚪ rejected",
        "expired": "⚪ expired",
        "failed": "🔴 failed",
    }.get(status, status)


def render_action(a: dict[str, Any], key: str) -> None:
    """One proposal with validation results and approve / reject / use-suggested-slot controls."""
    with st.container(border=True):
        st.markdown(
            f"**#{a['id']} · {a['summary']}**  \n{status_badge(a['status'])} · origin: {a['origin']}"
            + (f" ({a['origin_ref'][:12]})" if a.get("origin_ref") else "")
        )
        v = a["validation"]
        for e in v["errors"]:
            st.error(e, icon="⛔")
        for w in v["warnings"]:
            st.warning(w, icon="⚠️")
        if a["status"] != "pending":
            if a.get("result"):
                st.caption(f"Result: {a['result']}")
            return
        cols = st.columns([1, 1, 4])
        approve = cols[0].button("Approve", key=f"ap-{key}-{a['id']}", type="primary", disabled=bool(v["errors"]))
        if approve and api("POST", f"/actions/{a['id']}/approve"):
            st.success(f"Action #{a['id']} executed.")
            st.rerun()
        if cols[1].button("Reject", key=f"rj-{key}-{a['id']}"):
            api("POST", f"/actions/{a['id']}/reject")
            st.rerun()
        if v["suggestions"]:
            cols[2].caption("Free alternatives (all attendees available):")
            for i, s in enumerate(v["suggestions"]):
                label = f"Use {s['start_at'][:10]} {s['start_at'][11:16]}-{s['end_at'][11:16]}"
                if cols[2].button(label, key=f"sg-{key}-{a['id']}-{i}"):
                    new = api("POST", f"/actions/{a['id']}/revise", json=s)
                    if new:
                        st.success(f"Replaced by proposal #{new['id']}; approve it to apply.")
                        st.rerun()


# ---------------- pages ----------------


def page_overview(today: dt.date) -> None:
    st.header("Daily summary")
    day = st.date_input("Date", today)
    s = api("GET", "/summary/daily", params={"date": day.isoformat()})
    if not s:
        return
    st_ = s["stats"]
    c = st.columns(5)
    c[0].metric("Meetings", st_["meetings"], f"{st_['meeting_minutes']} min", delta_color="off")
    c[1].metric("Conflicts", len(s["conflicts"]))
    c[2].metric("Overdue tasks", len(s["overdue"]))
    c[3].metric("Due today", len(s["due_today"]))
    c[4].metric("Pending approvals", s["pending_approvals"])
    left, right = st.columns(2)
    with left:
        st.subheader("Agenda")
        if s["agenda"]:
            st.dataframe(pd.DataFrame(s["agenda"]), hide_index=True, width="stretch")
        else:
            st.info("No meetings.")
        for cf in s["conflicts"]:
            st.error(
                f"Conflict: **{cf['event_a']['title']}** overlaps **{cf['event_b']['title']}** "
                f"by {cf['overlap_minutes']} min ({', '.join(cf['shared_attendees'])})"
            )
    with right:
        st.subheader("Tasks needing attention")
        rows = (
            [{"when": "OVERDUE", **t} for t in s["overdue"]]
            + [{"when": "today", **t} for t in s["due_today"]]
            + [{"when": "next 7 days", **t} for t in s["upcoming_7_days"]]
        )
        if rows:
            st.dataframe(
                pd.DataFrame(rows)[["when", "title", "due_date", "priority", "status"]],
                hide_index=True,
                width="stretch",
            )
    if st.button("Generate AI briefing"):
        n = llm_call("Writing briefing", "GET", "/summary/daily", params={"date": day.isoformat(), "narrative": True})
        if n:
            st.info(n["narrative"])
            st.caption("Generated by the local model from the figures above only.")


def page_inbox() -> None:
    st.header("Inbox")
    emails = api("GET", "/emails") or []
    with st.expander("Add an email (stays local)"), st.form("add-email", clear_on_submit=True):
        sender = st.text_input("Sender email", "colleague@brightwave.example")
        name = st.text_input("Sender name", "Colleague")
        subject = st.text_input("Subject")
        body = st.text_area("Body", height=150)
        if st.form_submit_button("Add") and api(
            "POST", "/emails", json={"sender": sender, "sender_name": name, "subject": subject, "body": body}
        ):
            st.rerun()
    if not emails:
        return
    labels = {
        e["id"]: f"{'✅' if e['analyzed_at'] else '✉️'} {e['received_at'][:16]} · {e['sender_name']}: {e['subject']}"
        for e in emails
    }
    email_id = st.selectbox("Email", list(labels), format_func=labels.get)
    e = api("GET", f"/emails/{email_id}")
    st.markdown(f"**{e['subject']}**  \nFrom {e['sender_name']} <{e['sender']}> · {e['received_at']}")
    st.text(e["body"])
    if st.button("Analyze email", type="primary"):
        r = llm_call("Extracting tasks", "POST", f"/emails/{email_id}/analyze")
        if r:
            st.rerun()
    show_analysis(e.get("analysis"), "tasks")


def show_analysis(analysis: dict[str, Any] | None, key: str) -> None:
    if not analysis:
        return
    st.subheader("Analysis")
    st.caption(f"model {analysis['model']} · {analysis['latency_s']} s · attempts {analysis['attempts']}")
    for w in analysis["warnings"]:
        st.warning(w)
    a = analysis["analysis"]
    st.write(a["summary"])
    if a.get("decisions"):
        st.markdown("**Decisions**\n" + "\n".join(f"- {d}" for d in a["decisions"]))
    items = a.get("tasks", a.get("action_items", []))
    if not items:
        st.info("No action items found.")
    st.markdown("**Proposed tasks** (nothing is saved until you approve)")
    for action_id in analysis["action_ids"]:
        action = api("GET", f"/actions/{action_id}")
        if action:
            render_action(action, key)


def page_meetings() -> None:
    st.header("Meetings")
    items = api("GET", "/transcripts") or []
    labels = {t["id"]: f"{'✅' if t['analyzed_at'] else '🎙️'} {t['meeting_date']} · {t['title']}" for t in items}
    tid = st.selectbox("Transcript", list(labels), format_func=labels.get)
    t = api("GET", f"/transcripts/{tid}")
    st.caption("Attendees: " + ", ".join(t["attendees"]))
    with st.expander("Transcript", expanded=not t.get("analysis")):
        st.text(t["content"])
    if st.button("Summarize meeting", type="primary") and llm_call(
        "Summarizing", "POST", f"/transcripts/{tid}/analyze"
    ):
        st.rerun()
    show_analysis(t.get("analysis"), "meeting")


def page_tasks(today: dt.date) -> None:
    st.header("Tasks")
    show = st.radio("Show", ["open", "all", "done", "cancelled"], horizontal=True)
    params = {"open_only": True} if show == "open" else ({} if show == "all" else {"status": show})
    rows = api("GET", "/tasks", params=params) or []
    if rows:
        df = pd.DataFrame(rows)[["id", "title", "due_date", "priority", "status", "owner", "source"]]
        st.dataframe(df, hide_index=True, width="stretch")
    c1, c2 = st.columns(2)
    with c1, st.form("new-task"):
        st.subheader("Propose a new task")
        title = st.text_input("Title")
        prio = st.selectbox("Priority", ["medium", "high", "low"])
        due = st.date_input("Due date", None, min_value=today)
        if st.form_submit_button("Propose"):
            a = api(
                "POST",
                "/actions",
                json={
                    "kind": "create_task",
                    "payload": {"title": title, "priority": prio, "due_date": due.isoformat() if due else None},
                },
            )
            if a:
                st.session_state["last_proposal"] = a["id"]
    with c2, st.form("update-task"):
        st.subheader("Propose a status change")
        task_id = st.number_input("Task id", min_value=1, step=1)
        status = st.selectbox("New status", ["done", "in_progress", "open", "cancelled"])
        if st.form_submit_button("Propose"):
            a = api("POST", "/actions", json={"kind": "update_task", "payload": {"task_id": task_id, "status": status}})
            if a:
                st.session_state["last_proposal"] = a["id"]
    last_proposal()


def last_proposal() -> None:
    if pid := st.session_state.get("last_proposal"):
        a = api("GET", f"/actions/{pid}")
        if a:
            render_action(a, "last")


def page_calendar(today: dt.date, people: list[dict[str, Any]]) -> None:
    st.header("Calendar")
    c1, c2 = st.columns(2)
    start = c1.date_input("From", today)
    end = c2.date_input("To", today + dt.timedelta(days=11))
    events = api("GET", "/events", params={"start": start.isoformat(), "end": end.isoformat()}) or []
    if events:
        df = pd.DataFrame(events)
        df["attendees"] = df["attendees"].apply(", ".join)
        st.dataframe(
            df[["id", "title", "start_at", "end_at", "attendees", "location"]], hide_index=True, width="stretch"
        )
    conflicts = api("GET", "/calendar/conflicts", params={"start": start.isoformat(), "end": end.isoformat()}) or []
    st.subheader(f"Conflicts ({len(conflicts)})")
    for cf in conflicts:
        st.error(
            f"{cf['event_a']['start_at'][:16]} **{cf['event_a']['title']}** (#{cf['event_a']['id']}) overlaps "
            f"**{cf['event_b']['title']}** (#{cf['event_b']['id']}) by {cf['overlap_minutes']} min"
        )
    names = {p["id"]: p["name"] for p in people}
    left, right = st.columns(2)
    with left, st.form("slots"):
        st.subheader("Find a free slot")
        who = st.multiselect("Attendees", list(names), format_func=names.get)
        minutes = st.selectbox("Duration (min)", [30, 45, 60, 90], index=0)
        if st.form_submit_button("Suggest"):
            slots = api(
                "POST",
                "/calendar/suggest-slots",
                json={"duration_minutes": minutes, "attendees": who, "earliest": start.isoformat()},
            )
            st.session_state["slots"] = slots or []
        for s in st.session_state.get("slots", []):
            st.write(f"- {s['start_at'][:10]} {s['start_at'][11:16]}–{s['end_at'][11:16]}")
    with right, st.form("new-event"):
        st.subheader("Propose an event")
        title = st.text_input("Title")
        day = st.date_input("Day", today + dt.timedelta(days=1))
        t = st.time_input("Start", dt.time(10, 0), step=900)
        dur = st.selectbox("Duration", [30, 45, 60, 90])
        who2 = st.multiselect("Attendees ", list(names), format_func=names.get)
        if st.form_submit_button("Propose"):
            s_at = dt.datetime.combine(day, t)
            a = api(
                "POST",
                "/actions",
                json={
                    "kind": "create_event",
                    "payload": {
                        "title": title,
                        "start_at": s_at.isoformat(),
                        "end_at": (s_at + dt.timedelta(minutes=dur)).isoformat(),
                        "attendees": who2,
                    },
                },
            )
            if a:
                st.session_state["last_proposal"] = a["id"]
    last_proposal()


def page_assistant() -> None:
    st.header("Assistant")
    st.caption(
        "Ask about your tasks, calendar, emails and meetings, or request changes. Every change is proposed "
        "for your approval first."
    )
    if st.button("New conversation"):
        st.session_state.pop("conv", None)
        st.session_state["chat"] = []
    chat = st.session_state.setdefault("chat", [])
    for m in chat:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
            for n in m.get("notices", []):
                st.caption(f"ℹ️ {n}")
            if m.get("tools"):
                st.caption("Tools used: " + ", ".join(m["tools"]))
            for action_id in m.get("actions", []):
                a = api("GET", f"/actions/{action_id}")
                if a:
                    render_action(a, f"chat{action_id}")
    if prompt := st.chat_input("e.g. Find 30 minutes with Nora and Daniel next week"):
        chat.append({"role": "user", "content": prompt})
        r = llm_call(
            "Thinking",
            "POST",
            "/assistant/chat",
            json={"message": prompt, "conversation_id": st.session_state.get("conv")},
        )
        if r:
            st.session_state["conv"] = r["conversation_id"]
            chat.append(
                {
                    "role": "assistant",
                    "content": r["reply"],
                    "notices": r["notices"],
                    "tools": r["tool_calls"],
                    "actions": [a["id"] for a in r["actions"]],
                }
            )
        st.rerun()


def page_approvals() -> None:
    st.header("Approvals")
    pending = api("GET", "/actions", params={"status": "pending"}) or []
    st.subheader(f"Pending ({len(pending)})")
    if not pending:
        st.info("Nothing waiting for approval.")
    for a in pending:
        render_action(a, "approvals")
    st.subheader("History")
    history = [a for a in (api("GET", "/actions") or []) if a["status"] != "pending"]
    if history:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "id": a["id"],
                        "status": a["status"],
                        "summary": a["summary"],
                        "origin": a["origin"],
                        "decided_at": a["decided_at"],
                    }
                    for a in history
                ]
            ),
            hide_index=True,
            width="stretch",
        )


def page_savings() -> None:
    st.header("Estimated time savings")
    s = api("GET", "/savings")
    if not s:
        return
    c = st.columns(4)
    c[0].metric("Observed so far", f"{s['observed_saved_hours']} h")
    c[1].metric("Projected per week", f"{s['projected_weekly_hours']} h")
    c[2].metric("Projected per year", f"{s['projected_annual_hours']} h")
    c[3].metric("Annual value", f"{s['projected_annual_value']:,} {s['currency']}")
    st.dataframe(pd.DataFrame(s["activities"]).drop(columns=["activity"]), hide_index=True, width="stretch")
    st.markdown(
        f"**Formula:** `{s['formula']}`  \nHourly cost {s['hourly_cost']} {s['currency']}, "
        f"{s['working_weeks_per_year']} working weeks per year."
    )
    for n in s["notes"]:
        st.caption(f"• {n}")
    st.caption("Edit data/savings_assumptions.json to use your own figures.")


def main() -> None:
    h = health()
    today = dt.date.fromisoformat(h.get("today", dt.date.today().isoformat()))
    pages = ["Overview", "Inbox", "Meetings", "Tasks", "Calendar", "Assistant", "Approvals", "Savings"]
    pending = len(api("GET", "/actions", params={"status": "pending"}) or [])
    with st.sidebar:
        st.title("🗂️ Workplace Assistant")
        page = st.radio(
            "Navigate",
            pages,
            key="page",  # stable identity: navigation must survive reruns
            label_visibility="collapsed",
        )
        if pending:
            st.warning(f"{pending} change(s) awaiting approval")
        st.divider()
        st.caption(
            f"Today: {today:%a %d %b %Y}  \nModel: `{h.get('ollama', {}).get('model', '?')}`  \n"
            "All data is synthetic and stays on this machine."
        )
    people = api("GET", "/people") or []
    {
        "Overview": lambda: page_overview(today),
        "Inbox": page_inbox,
        "Meetings": page_meetings,
        "Tasks": lambda: page_tasks(today),
        "Calendar": lambda: page_calendar(today, people),
        "Assistant": page_assistant,
        "Approvals": page_approvals,
        "Savings": page_savings,
    }[page]()


main()
