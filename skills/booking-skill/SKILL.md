---
name: booking-skill
description: Book, move or cancel a NetraCare eye-clinic appointment for a signed-in patient. Finds free times, shows the clinic's read-back, and writes only after the patient says yes. Use when a patient asks to book, reschedule or cancel a visit.
metadata:
  roles: [patient]
  mcp_tools: [search_doctors, get_availability, list_my_appointments, preview_booking, preview_reschedule, preview_cancel, confirm]
---

# Booking skill

Book, reschedule or cancel appointments at the (fictional) NetraCare Eye Clinic through its MCP
server. The server acts as the signed-in patient: it only shows their own and their linked
dependants' appointments.

## When to use
- "Book me with Dr. Nair next Tuesday morning", "I need a glaucoma check-up".
- "Move my appointment to Friday", "cancel my visit on the 20th".

If the patient describes symptoms, use **triage-escalation-skill first**. An emergency always
comes before booking.

## Steps
1. **Find options.** Run `python scripts/booking.py find --specialty GLAUCOMA --from 2026-11-12 --to 2026-11-19`, or use `--doctor "Dr Nair"`. Specialty codes: CORNEA, RETINA, GLAUCOMA, PEDIATRIC, GENERAL. Offer up to 3 options.
2. **Preview.** When the patient picks an option, run `python scripts/booking.py preview --doctor-id <id> --slot <slot_id> [--slot <next>]`. It writes nothing. Show the `readback` exactly: doctor, date and time, patient, and any approval note.
3. **Confirm.** Only after the patient clearly says "yes" (not "yes but…", not a question), run `python scripts/booking.py confirm --token <confirmation_token>`. Report the status: `confirmed`, or `pending_approval` when the front desk must approve.
4. **Reschedule or cancel.** Use `list` to find the appointment, then `preview-reschedule` or `preview-cancel`, then `confirm`. Always preview first.

## Safety rules
- Never give medical advice or say which doctor a symptom "means". Use the triage skill's routing.
- Never call `confirm` without a fresh "yes" to the read-back you just showed.
- Tokens expire after 10 minutes and work for one user only: preview again if `confirmation_expired`.
- Errors such as `patient_not_found` or `slot_not_found` mean "not available to you". Don't retry with other IDs.

## Tools (clinic MCP server)
`search_doctors`, `get_availability`, `list_my_appointments`, `preview_booking`,
`preview_reschedule`, `preview_cancel`, `confirm`.
