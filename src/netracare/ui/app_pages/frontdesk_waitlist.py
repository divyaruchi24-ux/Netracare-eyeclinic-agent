import streamlit as st

from netracare.ui.components import call, fmt_local
from netracare.ui.state import get_client

client = get_client()
st.caption(
    "Patients waiting for a time, oldest first, with the free times that match them now "
    "(cancellations show up here). Offering a time is your approval: the patient has 2 hours "
    "to accept, then it can go to the next person."
)
queue = call(client.get, "/front-desk/waitlist") or []
if not queue:
    st.info("Nobody is waiting.")
for item in queue:
    e = item["entry"]
    head = (
        f"{e['from_date']} to {e['to_date']} · {e['appt_type'].replace('_', ' ')} · {e['status']}"
    )
    with st.container(border=True):
        st.markdown(f"**Patient** `{e['patient_id'][:8]}` · {head}")
        if not item["options"]:
            st.caption("No matching free time yet.")
        for o in item["options"]:
            cols = st.columns([4, 1])
            cols[0].write(fmt_local(o["start_utc"]))
            if cols[1].button("Offer", key=f"offer-{e['id']}-{o['slot_ids'][0]}"):
                if call(
                    client.post,
                    f"/front-desk/waitlist/{e['id']}/offer",
                    {"slot_ids": o["slot_ids"]},
                ):
                    st.success("Offered; the patient has been notified.")
