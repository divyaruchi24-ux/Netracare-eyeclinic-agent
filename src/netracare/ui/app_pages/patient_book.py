import streamlit as st

from netracare.ui.components import booking_widget, call
from netracare.ui.state import get_client

client = get_client()
me = client.me or {}
patients = [
    p for p in (call(client.get, f"/patients/{pid}") for pid in me.get("patient_ids", [])) if p
]
if not patients:
    st.info("No patient record is linked to this account yet. Please contact the front desk.")
    st.stop()

patient = st.selectbox(
    "Booking for",
    patients,
    format_func=lambda p: f"{p['full_name']}" + (" (child)" if p["is_minor"] else ""),
    key="book_patient",
)
if patient["is_minor"]:
    st.caption("Bookings for children are confirmed by the front desk.")
booking_widget(client, patient["id"], staff=False, key="patient_book")

with st.expander("Cost estimate", icon=":material/payments:"):
    cat = call(client.get, "/estimate/catalog")
    if cat:
        services = [s["service"] for s in cat["services"]]
        c1, c2, c3 = st.columns([3, 2, 1])
        service = c1.selectbox("Service", services, key="est_service")
        insurer = c2.selectbox(
            "Insurer (optional)", ["None", *[i["name"] for i in cat["insurers"]]], key="est_ins"
        )
        eyes = c3.selectbox("Eyes", [1, 2], key="est_eyes")
        est = call(
            client.get,
            "/estimate",
            service=service,
            insurer=None if insurer == "None" else insurer,
            eyes=eyes,
        )
        if est:
            st.metric("Estimated cost", f"₹{est['total_inr']:,}")
            st.markdown(est["coverage_note"])
            if est["cashless"] is not None:
                st.caption(
                    "Cashless claims: " + ("available" if est["cashless"] else "not available")
                )
            for note in est["notes"]:
                st.caption(note)
            st.caption(
                f"{est['disclaimer']} Source: {est['source']} (from {est['effective_date']})."
            )

with st.expander("Waitlist: get offered an earlier time", icon=":material/hourglass_top:"):
    st.caption(
        "If no time suits you, join the waitlist. When a time opens up, the front desk can offer "
        "it to you; you then have 2 hours to accept."
    )
    for e in call(client.get, "/me/waitlist") or []:
        who = "the chosen doctor" if e["doctor_id"] else f"any {e['specialty_code']} doctor"
        line = f"{e['from_date']} to {e['to_date']} · {who} · **{e['status']}**"
        cols = st.columns([4, 1, 1])
        cols[0].markdown(line)
        if e["status"] == "offered":
            if cols[1].button("Accept", key=f"wl-acc-{e['id']}", type="primary"):
                done = call(client.post, f"/me/waitlist/{e['id']}/accept")
                if done:
                    st.success("Booked from the waitlist. See My appointments.")
        if cols[2].button("Leave", key=f"wl-leave-{e['id']}"):
            call(client.post, f"/me/waitlist/{e['id']}/leave")
            st.rerun()
    with st.form("waitlist_join"):
        specs = call(client.get, "/specialties") or []
        spec = st.selectbox("Specialty", [s["code"] for s in specs], key="wl_spec")
        c1, c2 = st.columns(2)
        start = c1.date_input("From", key="wl_from")
        end = c2.date_input("To", key="wl_to")
        if st.form_submit_button("Join the waitlist"):
            ok = call(
                client.post,
                "/me/waitlist",
                {
                    "patient_id": patient["id"],
                    "specialty_code": spec,
                    "from_date": start.isoformat(),
                    "to_date": end.isoformat(),
                },
            )
            if ok:
                st.success("You're on the waitlist.")
