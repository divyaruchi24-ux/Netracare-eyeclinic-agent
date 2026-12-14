import streamlit as st

from netracare.ui.components import call
from netracare.ui.state import get_client

client = get_client()
role = client.role

st.caption(
    "Lab tests run by our partner lab. We show statuses only: your doctor reviews every report "
    "with you. NetraCare never interprets lab results."
)


def _when(value: str | None) -> str:
    return value[:16].replace("T", " ") if value else "—"


def _table(orders: list[dict[str, object]], *, with_patient: bool = False) -> None:
    rows = []
    for o in orders:
        row = {
            "Test": o["test_name"],
            "Doctor": o["doctor_name"],
            "Status": str(o["status"]).replace("_", " "),
            "Ordered": _when(str(o["ordered_at"])),
            "Pickup": _when(o.get("pickup_window_start")),  # type: ignore[arg-type]
        }
        if with_patient:
            row = {"Order": o["lab_order_ref"], **row}
        rows.append(row)
    st.dataframe(rows, hide_index=True, width="stretch")


if role == "patient":
    orders = call(client.get, "/me/lab-orders") or []
    if not orders:
        st.info("No lab tests on your record.")
    for o in orders:
        with st.container(border=True):
            st.markdown(f"**{o['test_name']}** · ordered by {o['doctor_name']}")
            st.markdown(o["message"])
            if o["status"] in ("ordered", "sample_scheduled"):
                key = f"windows-{o['order_id']}"
                if st.button("Schedule a sample pickup", key=f"btn-{o['order_id']}"):
                    got = call(client.get, f"/me/lab-orders/{o['order_id']}/pickup-windows")
                    st.session_state[key] = (got or {}).get("windows", [])
                windows = st.session_state.get(key) or []
                if windows:
                    choice = st.radio(
                        "Pickup window (2 hours)",
                        windows,
                        format_func=_when,
                        key=f"radio-{o['order_id']}",
                    )
                    if st.button("Confirm pickup", key=f"ok-{o['order_id']}", type="primary"):
                        done = call(
                            client.post,
                            f"/me/lab-orders/{o['order_id']}/pickup",
                            {"window_start": choice},
                        )
                        if done:
                            st.session_state.pop(key, None)
                            st.success(done["message"])
elif role == "doctor":
    st.subheader("Reports ready for your review")
    ready = call(client.get, "/doctors/me/lab-reports-ready") or []
    if ready:
        _table(ready, with_patient=True)
        st.caption("Open the report in the lab's portal; discuss it with the patient at the visit.")
    else:
        st.info("No reports waiting.")
else:
    orders = call(client.get, "/front-desk/lab-orders") or []
    _table(orders, with_patient=True)
