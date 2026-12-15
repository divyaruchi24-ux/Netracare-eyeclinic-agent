from datetime import date

import streamlit as st

from netracare.ui.components import call
from netracare.ui.state import get_client

client = get_client()
day = st.date_input("Day", value=date.today(), key="brief_day")
briefs = call(client.get, "/doctors/me/briefs", day=day.isoformat()) or []
st.caption(
    "Assembled from the record before each visit: no AI. The reason for the visit is what the "
    "patient told us, shown exactly as given."
)
if not briefs:
    st.info("No visits on this day.")
for b in briefs:
    when = b["start_local"][11:16]
    label = f"{when} · {b['patient_name']} ({b['age']}{', child' if b['is_minor'] else ''})"
    with st.expander(label, expanded=len(briefs) == 1):
        st.markdown(
            f"**Visit:** {b['appt_type'].replace('_', ' ')} · {b['status'].replace('_', ' ')}"
        )
        st.markdown(f"**Reason** · _{b['reason_label']}_")
        st.text(b["reason"] or "(none given)")
        if b["approval_reasons"]:
            st.markdown("**Needed front-desk approval:** " + ", ".join(b["approval_reasons"]))
        if b["red_flags"]:
            st.markdown("**Red-flag history (last 6 months)**")
            st.dataframe(b["red_flags"], hide_index=True, width="stretch")
        st.markdown(f"**Prior visits** · no-shows: {b['no_show_count']}")
        if b["prior_visits"]:
            st.dataframe(b["prior_visits"], hide_index=True, width="stretch")
        else:
            st.caption("First visit.")
        if b["lab_orders"]:
            st.markdown("**Lab tests** (statuses only; review reports in the lab portal)")
            st.dataframe(b["lab_orders"], hide_index=True, width="stretch")
