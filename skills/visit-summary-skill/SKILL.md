---
name: visit-summary-skill
description: For NetraCare doctors - turn your own visit notes into a patient-friendly summary draft for one of your appointments. Drafts only; you review, edit and approve in the clinic UI before the patient sees anything. Use when a doctor asks to write up or summarise a visit.
metadata:
  roles: [doctor]
  mcp_tools: [list_my_appointments, draft_visit_summary]
---

# Visit summary skill (doctors)

Creates a **draft** visit summary from the doctor's notes. The clinic's own pipeline writes it,
flags anything that needs attention (e.g. a medicine dose missing from the notes), and keeps it
hidden from the patient until the doctor approves it in the UI (**Visit notes** page).

## When to use
"Draft the summary for my 10:00 with Ravi", "write up today's cataract follow-up".

## Steps
1. If you don't have the appointment ID, run `python scripts/summary.py list` and pick the
   appointment with the doctor.
2. Run `python scripts/summary.py draft --appointment-id <id> --notes "<the doctor's notes, verbatim>"`.
3. Show the doctor the `draft` and every item in `needs_attention`, then remind them: **review
   and approve on the Visit notes page**. Nothing reaches the patient until they do.

## Safety rules
- Use the doctor's notes as given. Don't add diagnoses, medicines or doses that aren't in them.
- Works for the doctor's own appointments only; others come back `not_found`.
- Never present the draft as final, and never send it to the patient yourself.

## Tools (clinic MCP server)
`list_my_appointments` (the doctor's schedule), `draft_visit_summary`.
