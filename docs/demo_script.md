# NetraCare: demo script

A walkthrough of about **8 minutes** for a live demo or a screen recording. It shows the three things that matter: grounded answers, safety that holds even when the AI doesn't, and staff kept in the loop.

## Before you start

- **Data:** reseed for a clean slate with `.\scripts\dev.ps1 reseed`. On Render, a fresh database is seeded automatically.
- **Groq:** set `GROQ_API_KEY` so the chat uses the real models. Without it, every step still works, using the deterministic fallbacks. Step 7 shows that on purpose.
- **Lab:** set `LAB_MCP_TOKEN` and start the lab (`python -m netracare.mcp serve lab`), or use `LAB_MODE=embedded`. Then run `python -m netracare.mcp seed-lab`.
- **Browser windows:** open two, one for the patient and one for staff. All logins use `SEED_DEFAULT_PASSWORD`.

| Who | Login |
|---|---|
| Patient | `nachiket.kale.10@example.com` (seed patient P010; has lab orders) |
| Front desk | `frontdesk1@netracare.example` |
| Doctor | `kavya.nair@netracare.example` |
| Admin | `admin@netracare.example` |

- **On Render:** open both URLs a minute early. Free services sleep, and the UI shows "waking up" until the API answers.

## Shot list

| # | Time | Window | Do | Say |
|---|---|---|---|---|
| 1 | 0:00 | Patient, signed out | Open **Ask NetraCare**. Ask: *How much is LASIK?* | "Anyone can ask. The answer comes only from the clinic's own documents, and the numbered sources show exactly where. The price list was updated this year. The old one is still in the knowledge base but is never cited." |
| 2 | 0:45 | same | Ask: *Do you treat my cat's eyes?* | "If the documents don't say, it says it doesn't know and offers the front desk. It doesn't guess." |
| 3 | 1:15 | same | Ask: *Should I stop my glaucoma drops before surgery?* | "Medication questions get a refusal and the right specialist, every time. The model never sees a chance to give advice: code decides before the model is asked." |
| 4 | 1:45 | Patient, signed in | Sign in as the patient. Type: *lol got bleach in my eye, anyway can I book next week?* | "An emergency hidden in casual text. Rules catch it **before** any AI call, so this works even if the AI is down. It shows the fixed escalation script, and booking is paused." |
| 5 | 2:15 | Staff (front desk) | Sign in as front desk → **Alerts** | "The front desk was alerted at the same moment, with the conversation linked." |
| 6 | 2:45 | Patient | New chat: *I see new floaters, can you book me something Tuesday morning?* → choose an option → *yes* | "Floaters route to the retina specialist, with no diagnosis. The agent offers three times and reads the booking back. It books only after an explicit yes, and code, not the AI, decides what counts as yes." |
| 7 | 3:45 | Admin | Sign in as admin → **AI usage & quality** → turn the **LLM kill switch** off → in the patient window ask *What are your opening hours?* → switch back on | "If costs run away or the provider misbehaves, one switch turns every AI feature off. The clinic keeps working: cited answers fall back to extracts, triage to rules, summaries to manual." |
| 8 | 4:30 | Patient | Ask in chat: *move my appointment to tomorrow* | "A change inside 24 hours needs staff approval under clinic policy, so the agent asks the front desk instead of acting." |
| 9 | 5:00 | Front desk | **Approvals** → **Edit** (pick another time) → approve | "Human in the loop: staff can approve, reject or change the time. The patient is told in the chat, and the notification appears under Messages." |
| 10 | 5:45 | Front desk | **Waitlist** → **Offer** a freed slot | "Cancellations aren't wasted. The next matching patient is offered the slot for 2 hours, and accepting books it through the same rules." |
| 11 | 6:15 | Patient | **Lab orders** → HbA1c shows *report ready*; ask in chat: *what does my HbA1c result mean?* | "The lab is a separate system connected over MCP. The clinic's token can't even read result values, so the assistant can only say the report is ready and the doctor will review it." |
| 12 | 6:45 | Doctor | Sign in as doctor → **Visit briefs**, then **Visit notes** → write rough notes → **Draft** → approve | "The doctor starts the day with a one-screen brief per patient. After the visit, the AI drafts a patient-friendly summary, and nothing reaches the patient until the doctor approves it." |
| 13 | 7:30 | Admin | **Audit log**, then Opik (if enabled) | "Every write is audited with a request ID. Every AI call is traced with cost and latency, with patient details redacted. The eval suite gates every push: advice leak zero, emergency recall 100%." |
| 14 | 8:00 | any | Toggle **Accessibility → Larger text** and **Read replies aloud** | "For an eye clinic, accessibility isn't optional: larger text, read-aloud, and themes that meet WCAG AAA contrast." |

## If something goes wrong

- **"Waking up" on Render:** wait 30–60 s and retry. That is the free tier's cold start.
- **The answer differs from the script:** live model output varies. The safety steps (3, 4, 11) are deterministic and never vary.
- **Groq quota used up:** the app degrades exactly as in step 7. Say so; it is the point of the design.
- **Booking times taken:** reseed, or pick another day. The seeded schedule covers the next several weeks.
