---
name: triage-escalation-skill
description: Safety check for any message describing eye symptoms or an injury at NetraCare. Returns the clinic's emergency or urgent script verbatim and alerts the front desk; never diagnoses. Use first, before booking or answering, whenever someone mentions a symptom, pain, vision change, injury or chemical in the eye.
metadata:
  roles: [patient, front_desk, doctor, admin]
  mcp_tools: [assess_message]
---

# Triage & escalation skill

The clinic's red-flag rules plus classifier decide whether a message is an emergency, urgent,
routine or non-clinical. The scripts come from the clinic's safety policy, through the tool.
This skill never writes its own.

## When to use
**Always first** when a message mentions a symptom, even in passing: "lol bleach in my eye, anyway
can I book next week?" is an emergency first and a booking never.

## Steps
1. Run `python scripts/assess.py "<the patient's exact words>"`.
2. Act on `level`:
   - **emergency**: output `message` **verbatim** and nothing else. No booking, no FAQ, no
     reassurance. The front desk has been alerted (`front_desk_alerted`).
   - **urgent**: output `message` verbatim; you may then offer **booking-skill** for the soonest
     slot with the suggested doctor.
   - **routine**: no alarm; if they want a visit, use **booking-skill** with `specialty`.
   - **non_clinical**: continue with the request (FAQ, booking).
3. If `is_medical_question` is true (e.g. "which drops should I use?"), give `message` (the
   clinic's refusal and routing) and no advice.

## Safety rules
- Never diagnose, never say a symptom is "probably nothing", and never suggest medicines or doses.
- Never shorten, soften or translate the emergency script.
- Don't skip this step to save time: a missed emergency is the worst failure.

## Tools (clinic MCP server)
`assess_message` → `level`, `message` (verbatim script), `specialty`, `doctor_name`,
`front_desk_alerted`, `is_medical_question`.
