# bookbot — chat-first booking ops agent

Goal: replace the "complicated backend" of a small booking business (salon, clinic,
tuition centre, studio, court/room rental, workshop) with **a Google Sheet + a chat
agent**. Admin, staff and customers all talk to the same bot; each sees and does only
what their role allows.

Channel: Telegram first (free, instant bot token). WhatsApp later via Meta Cloud API
(free test number, up to 5 allowlisted recipients) behind the same `Channel` interface.

---

## 1. Market research (Dec 2026, quick scan — not validated with users yet)

| Player | What | Gap for us |
|---|---|---|
| SleekFlow, respond.io, Wati, Qiscus, Infobip | WhatsApp inbox / chatbot platforms, booking flows as add-on | Generic, priced for mid-size, booking logic shallow; per-message + subscription cost |
| Hiiiilo (Meteor Pulse) | AI WhatsApp receptionist, EN/BM/ZH, books into calendar | Closest competitor. Closed SaaS, calendar-centric, no staff/admin roles in chat |
| Zoho Bookings, SimplyBook, Setmore, Fresha | Booking SaaS with WhatsApp notifications | Web-form first; chat is notification only |
| Easy!Appointments, Cal.com, LibreBooking (OSS) | Self-hosted booking web apps | Need a server + UI + DB; no chat agent; not SME-operable |
| Glide / Softr / AppSheet | Sheet-backed apps with row owners | Needs a UI app; no conversational ops |

**Positioning:** open-source, *sheet-as-database*, *chat-as-UI*, *role-aware agent*.
Owner keeps the data in a Sheet they already understand; no backend, no admin panel.

Pains we target (from vendor material + MY SME context, to validate in interviews):
1. Bookings/reschedules handled by hand in WhatsApp → slow replies, double bookings.
2. Owner can't answer "who's unpaid / who's coming tomorrow" without scrolling chats.
3. Manual bank-transfer/DuitNow verification; chasing payment is awkward.
4. No-shows → want reminders + deposits.
5. Staff leave / ad-hoc hours not reflected anywhere customers can see.

Validation before scaling: talk to 5 operators (tuition centre, salon, clinic, futsal/
badminton court, studio). Build signal = 3/5 feel strong pain.

---

## 2. Key decisions

| Decision | Choice | Why |
|---|---|---|
| Storage | Google Sheet (one spreadsheet per business) behind a `Store` interface | Owner-readable; swap to SQLite/Postgres later without touching services |
| Row-level permissions | **Enforced by the bot, not by Sheets** | Sheets sharing is whole-file; hidden rows are cosmetic. Only the owner/admins + the service account get the sheet. Staff/customers only ever see data through the bot |
| Identity | From the channel (Telegram user id), never from the LLM | LLM can't escalate itself; principal is injected into every tool call |
| Authorisation | In the service layer (`policy.py`), not the prompt | Prompt injection can't bypass it. Risky agent actions also need a button press, because an admin's agent reads text customers wrote |
| Concurrency | Single bot process + async lock around read-check-write; re-read before booking | Sheets has no transactions |
| API quota | Sheets: 60 req/min per user (service account = one user), 300/min per project. In-process cache (TTL) + invalidate on write | Stays well under quota for an SME |
| Timestamps | ISO-8601 with offset in the business timezone (e.g. `2026-12-11T10:00:00+08:00`) | Unambiguous *and* readable by the owner in the sheet |
| LLM | Pluggable: Claude (Anthropic SDK) or any OpenAI-compatible local server (Ollama, LM Studio, llama.cpp) | Free local tokens possible because rules live in services; the model only picks tools |
| "Always-on" | One long-running process: chat handlers + a 1-minute tick (reminders, payment nudges, hold expiry). LLM runs only when a message arrives | Event-driven agent: cheap when idle, proactive without an LLM |
| Packaging | v0 `pip install` + `setup` wizard; next a PyInstaller .exe + Ollama installer | Model weights stay outside the exe |
| Payments v1 | Manual: instructions → customer claims "paid" (+ref/screenshot) → admin verify/reject | Matches how MY SMEs actually get paid (transfer/DuitNow). Gateway webhook later |
| Scheduler | python-telegram-bot `JobQueue` tick every minute | No extra infra |

---

## 3. Roles & permissions

| Capability | customer | staff | admin |
|---|---|---|---|
| List resources/services, prices, forms | ✓ | ✓ | ✓ |
| Find available slots | ✓ | ✓ | ✓ |
| Create booking | for self | for a customer, on own resources | anyone, any resource |
| List bookings | own only | bookings on resources they own | all |
| Cancel / reschedule | own, before cutoff | own resources | any |
| Mark completed / no-show | — | own resources | any |
| Claim payment | own bookings | — | — |
| Verify / reject payment | — | — | ✓ |
| Add schedule override (leave, extra hours) | — | own resources | any (incl. `*` = all, e.g. public holiday) |
| Vouchers: apply | ✓ | ✓ | ✓ |
| Vouchers: create / list | — | — | ✓ |
| Reports (day summary, unpaid list) | — | own resources | all |
| Change user roles | — | — | ✓ |

Field-level: customers never see other customers. Staff see name + phone only for
bookings on their own resources.

Bootstrap: `ADMIN_TELEGRAM_IDS` env → admin on first contact. Everyone else starts as
`customer`; admin promotes via chat ("make @ali staff for Ali-Stylist") or by editing
the `users` tab.

---

## 4. Sheet schema (one tab each; header row = column names)

**settings** — `key, value`
`business_name, timezone (Asia/Kuala_Lumpur), currency (MYR), hold_minutes (30),
cancel_cutoff_hours (24), reminder_hours (24,2), payment_instructions,
pay_reminder_minutes (15, must be under hold_minutes)`

**users** — `id, channel, channel_user_id, name, phone, role, created_at`

**resources** — `id, name, kind (person|room|machine|service), owner_user_id, capacity,
slot_minutes, buffer_minutes, price, deposit, form_id, active, group`
- `person`: a staff member's time (owner_user_id = that staff)
- `room|machine`: capacity ≥ 1 (e.g. 3 identical washers → capacity 3)

**hours** — `resource_id, weekday (0=Mon..6=Sun), start (HH:MM), end (HH:MM)`
Multiple rows per day allowed (split shifts).

**overrides** — `id, resource_id ('*' = all), date, start, end, kind, reason, created_by`
- `closed` with blank start/end → whole day off (leave, holiday)
- `closed` with start/end → block that window (meeting, maintenance)
- `cancelled` → undone, kept as history
- `open` → **replaces** weekly hours for that date (special opening, OT)
Resolution per date: open overrides (if any) replace weekly hours → subtract all closed.

**bookings** — `id, resource_id, customer_user_id, start, end, status, price, discount,
amount_due, voucher_code, payment_status, payment_ref, form_answers (JSON),
reminders_sent, created_by, created_at, updated_at, hold_until`
- `status`: `pending_payment → confirmed → completed | no_show`, any → `cancelled`
- `payment_status`: `unpaid → claimed → paid` (reject → back to `unpaid`), `waived`
- Free bookings (amount_due 0) go straight to `confirmed` / `waived`.
- Unpaid `pending_payment` past `hold_until` → auto-cancel (slot released). Set to now +
  `hold_minutes` on booking, and again when an admin rejects a claim.

**vouchers** — `code, kind (percent|fixed|pass), value, max_uses, used, valid_from,
valid_to, resource_ids (comma, blank=all), user_id (blank=anyone), active`
- `percent` 10 → 10% off; `fixed` 20 → RM20 off; `pass` → prepaid package
  (e.g. 10-session pass: max_uses 10, makes booking free).

**packages** — `id, name, resource_ids, sessions, price, valid_days, active`
**purchases** — `id, package_id, user_id, name, sessions, price, valid_days, resource_ids, payment_status,
payment_ref, voucher_code, created_at, updated_at`
- Terms are copied at purchase, so editing a package never changes what someone already bought.
- Verified purchase → a `pass` voucher `PASS-<purchase id>` for that customer.

**forms** — `form_id, field, label, type (text|number|choice|bool|date), required, options`
Resource with `form_id` → agent asks these questions before booking; answers validated
and stored as JSON in `bookings.form_answers`.

**audit** — `at, actor_user_id, role, action, target, detail, via` (append-only, every write).

---

## 5. Use-case flows

**Customer: "any slot Sat morning for haircut?"** → `find_slots(resource, date)` →
list → "book 10:30" → agent asks form fields (if any) + voucher → `quote` → confirm →
`create_booking` → `pending_payment` + payment instructions (or `confirmed` if free).

**Customer: "paid already"** → `claim_payment(booking, ref)` → status `claimed` → all
admins pinged with **Verify / Reject** buttons → verify → `paid` + `confirmed` →
customer notified.

**Staff: "I'm on leave next Friday"** → `add_override(own resource, date, closed)`.
Existing bookings in that window are reported back so staff/admin can reschedule.

**Admin: "who hasn't paid?" / "tomorrow's schedule?"** → `list_bookings` /
`day_summary` (all rows).

**Admin: "create promo RAYA20 20% off until 31 Jan, 50 uses"** → `create_voucher`.

**Reminders (tick every minute):**
- booking starts within each `reminder_hours` → remind customer once per threshold
- `pending_payment` & `unpaid` past `pay_reminder_minutes` → nudge customer once
- `claimed` → nudge admins (button) if still unverified
- hold expired → auto-cancel + tell customer

---

## 6. Code layout

```
bookbot/
  PLAN.md, README.md, AGENTS.md, pyproject.toml, .env.example
  bookbot/
    __main__.py          CLI: run | chat | setup | init-sheet
    config.py            .env → Config, builds store + LLM provider
    context.py           Ctx: store, clock, settings, audit, notification outbox
    policy.py            Principal, role checks, errors
    timeutil.py          tz parse/format helpers
    demo.py              demo business (tests, terminal chat, sheet seed)
    store/
      base.py            TABLES (sheet schema) + Store protocol
      memory.py          in-memory store
      sheets.py          gspread store: TTL cache, lock, backoff
    services/
      availability.py    weekly hours + overrides − bookings (capacity, buffer) → slots
      pricing.py         price, deposit, vouchers/promo/passes
      forms.py           dynamic form validation
      bookings.py        create/list/cancel/reschedule/status, payment claim/verify, day summary
      overrides.py       leave, holidays, special hours (+ clash report)
      users.py           identify on first contact, profile, roles
      reminders.py       the 1-minute tick + morning summary
      packages.py        sell sessions in bulk → pass voucher
      insights.py        slot suggestions, workload, balancing, alerts (read-only)
      settings.py        settings the owner may change by chat
    agent/
      tools.py           tool specs, role filter, safe dispatch
      providers.py       AnthropicProvider, OpenAICompatProvider (local models)
      agent.py           provider-neutral tool loop, per-user text history
    channels/
      telegram_bot.py    chat, photo receipts → admins, ✅/❌ buttons, JobQueue tick
  tests/                 pytest, in-memory store, fixed clock, scripted LLM; no network
```

---

## 7. Roadmap

- **v0 (this repo):** Telegram, Sheets, roles, slots + overrides, capacity, vouchers,
  forms, manual payment verify, reminders, audit, demo seed.
- **v1:** WhatsApp Cloud API channel; payment gateway webhook (Billplz / ToyyibPay /
  Stripe / HitPay) → auto `paid`; multi-language templates for reminders.
- **v2:** waitlist on full slots, recurring bookings, SQLite/Postgres store for >~5k
  bookings, multi-business (one sheet per tenant).

Risks: Sheets quota & no transactions (mitigated: single process + cache + lock);
LLM cost (cheap model, short context); PDPA for clinics (health data = sensitive →
explicit consent field in forms, keep form answers minimal).
