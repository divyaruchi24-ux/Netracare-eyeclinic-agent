import streamlit as st

from netracare.ui.components import call
from netracare.ui.state import get_client

client = get_client()
days = st.segmented_control(
    "Period",
    [7, 30, 90],
    default=30,
    format_func=lambda d: f"{d} days",
    key="usage_days",
    required=True,
)
u = call(client.get, "/admin/llm-usage", days=days)
if not u:
    st.stop()

m = st.container(horizontal=True)
with m:
    st.metric("Today", f"${u['today_usd']:.4f}", f"of ${u['daily_budget_usd']:.2f}", border=True)
    st.metric(
        "Month to date",
        f"${u['month_to_date_usd']:.4f}",
        f"of ${u['monthly_budget_usd']:.2f}",
        border=True,
    )
    st.metric("Calls", u["total_calls"], border=True)
    st.metric("Failed", sum(v for k, v in u["by_status"].items() if k != "ok"), border=True)

if u["by_day"]:
    st.subheader("Daily cost (USD)")
    st.bar_chart({"cost": u["by_day"]}, x_label="Day", y_label="USD")

c1, c2 = st.columns(2)
with c1:
    st.subheader("By model")
    st.dataframe(
        [{"Model": k, **v} for k, v in u["by_model"].items()], hide_index=True, width="stretch"
    )
with c2:
    st.subheader("By feature")
    st.dataframe(
        [{"Feature": k, **v} for k, v in u["by_purpose"].items()], hide_index=True, width="stretch"
    )

st.subheader("Quality in production")
q = call(client.get, "/admin/ai-quality", days=days)
if q:
    qm = st.container(horizontal=True)
    with qm:
        st.metric("Conversations", q["conversations"], border=True)
        st.metric(
            "Cost / conversation",
            f"${q['cost_per_conversation_mean']:.5f}",
            f"p95 ${q['cost_per_conversation_p95']:.5f}",
            delta_color="off",
            border=True,
        )
        st.metric(
            "Emergencies", q["emergencies"], f"{q['urgent']} urgent", delta_color="off", border=True
        )
        st.metric("Refusals", q["refusals"], border=True)
        st.metric("Handoffs", q["handoffs"], border=True)
    q1, q2 = st.columns(2)
    with q1:
        st.markdown("**LLM latency and errors by feature**")
        st.dataframe(
            [
                {
                    "Feature": k,
                    "Calls": v["calls"],
                    "p50 ms": v["p50_ms"],
                    "p95 ms": v["p95_ms"],
                    "Error rate": f"{v['error_rate']:.1%}",
                }
                for k, v in q["llm"].items()
            ],
            hide_index=True,
            width="stretch",
        )
    with q2:
        st.markdown("**Intent mix**")
        if q["intents"]:
            st.bar_chart({"turns": q["intents"]}, horizontal=True, x_label="Turns")
        else:
            st.caption("No chat traffic in this period.")
    psi = "-" if q["drift_psi"] is None else f"{q['drift_psi']:.3f}"
    st.markdown(
        f"**Drift vs the golden router set:** PSI {psi} ({q['drift_status']})"
        + (f"; few golden cases for: {', '.join(q['under_covered'])}" if q["under_covered"] else "")
    )
    with st.expander(f"KB gaps: refused clinic questions ({len(q['kb_gaps'])})"):
        if q["kb_gaps"]:
            st.dataframe(q["kb_gaps"], hide_index=True, width="stretch")
        else:
            st.caption("None in this period.")
    st.caption(
        f"Eval experiments and traces: Opik project `{q['opik_project']}` (evals in "
        "`netracare-evals`). Questions are shown with phone numbers and emails masked."
    )

st.subheader("LLM kill switch")
sw = call(client.get, "/admin/llm-switch") or {}
budget = sw.get("budget") or {}
if budget.get("warning"):
    st.warning(
        f"Today's LLM spend is {budget.get('ratio', 0):.0%} of the daily budget "
        f"(${budget.get('spent_today_usd', 0):.4f} of ${budget.get('daily_budget_usd', 0):.2f}).",
        icon=":material/savings:",
    )
st.caption(
    "Off: every feature falls back to rules, templates and quoted clinic text (no AI calls). "
    "Takes effect immediately; kept across restarts; audited."
)
on = bool(sw.get("enabled", True))
st.markdown(f"AI features are **{'ON' if on else 'OFF'}**")
with st.form("llm_switch"):
    reason = st.text_input("Reason (required)", max_chars=200)
    flip = st.form_submit_button("Turn AI off" if on else "Turn AI back on", type="primary")
if flip:
    if not reason.strip():
        st.warning("Please give a reason (it goes into the audit log).")
    elif call(client.post, "/admin/llm-switch", {"enabled": not on, "reason": reason.strip()}):
        st.rerun()

st.subheader("Agent skills")
st.caption(
    "Packaged in skills/ for Claude Code and other MCP clients; each is checked against the "
    "clinic MCP server's per-role scopes."
)
skills = call(client.get, "/admin/skills") or []
st.dataframe(
    [
        {
            "Skill": s["name"],
            "Roles": ", ".join(s["roles"]),
            "MCP tools": ", ".join(s["tools"]),
            "Valid": "yes" if s["valid"] else "; ".join(s["errors"]),
        }
        for s in skills
    ],
    hide_index=True,
    width="stretch",
)

st.subheader("Recent calls")
st.caption("Prompt and response text are never stored; only usage metadata.")
st.dataframe(
    [
        {
            "When": c["at_utc"][:19].replace("T", " "),
            "Feature": c["purpose"],
            "Prompt": f"{c['prompt_id']}@v{c['prompt_version']}",
            "Model": c["model"],
            "Tokens in/out": f"{c['input_tokens']}/{c['output_tokens']}",
            "Cost": c["cost_usd"],
            "Latency ms": c["latency_ms"],
            "Status": c["error_code"] or c["status"],
        }
        for c in u["recent"]
    ],
    hide_index=True,
    width="stretch",
)
