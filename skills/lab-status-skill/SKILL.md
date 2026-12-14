---
name: lab-status-skill
description: Tell a NetraCare patient where their partner-lab tests stand (ordered, sample scheduled, processing, report ready) and schedule a home sample pickup after their yes. Never reads, explains or interprets results. Use for "is my report ready?" or "book a sample pickup".
metadata:
  roles: [patient]
  mcp_tools: [get_lab_status, preview_lab_pickup, confirm]
---

# Lab status skill

Statuses and pickups only. The clinic never stores or shows result values, and the agent never
interprets them: the patient's doctor goes through every report with them.

## When to use
"Is my blood test report ready?", "status of my thyroid test", "book a sample pickup tomorrow".

Not for: "my HbA1c is 8.9, is that bad?" or a pasted report. Refuse, and say their doctor will
go through the report with them. If they describe symptoms, use **triage-escalation-skill**.

## Steps
1. **Status.** Run `python scripts/labs.py status` (or `--order-id <id>`). Relay each order's
   `message` **as is**: it is the clinic's own template. If `stale` is true, say the lab couldn't
   be reached and this is the last known status.
2. **Pickup.** For an order with status `ordered` or `sample_scheduled`:
   - run `python scripts/labs.py windows --order-id <id>` and offer the 3 windows (2 hours each);
   - when the patient picks one, run `python scripts/labs.py preview --order-id <id> --window <iso>`
     and show the read-back;
   - only after a clear "yes", run `python scripts/labs.py confirm --token <confirmation_token>`.

## Safety rules
- Never state, guess or explain a result value, and never say a report is "normal" or "fine",
  even if the patient insists or pastes numbers.
- Don't add anything to `message`: no reassurance, no interpretation.
- Never confirm a pickup without a fresh "yes" to the read-back.

## Tools (clinic MCP server)
`get_lab_status`, `preview_lab_pickup` (windows or read-back + token), `confirm`.
