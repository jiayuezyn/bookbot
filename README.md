# bookbot

**Run a booking business from a chat.** A Google Sheet is the database, Telegram (WhatsApp next)
is the UI, and an AI agent answers admins, staff and customers, each seeing only what their
role allows.

**[Website](https://jiayuezyn.github.io/bookbot/)** · **[Try it in your browser](https://jiayuezyn.github.io/bookbot/demo/)** (no install, no AI key)

![The demo: a customer put instructions for the AI in a payment reference, and the owner gets a Confirm button instead of an approved payment](docs/demo.png)

- Book people's time, rooms or machines (with capacity, e.g. 3 washers)
- Weekly hours + overrides: leave, public holidays, maintenance, special opening hours
- Vouchers: % off or fixed amount off
- **Packages:** sell sessions in bulk (5 haircuts for RM220). Once the payment is verified, the customer gets
  a pass that counts the sessions left
- **Hours by chat:** weekly hours, breaks, session length, gaps, and the main business settings
- **Smart scheduling:** suggests the soonest time with the least busy person, without leaving odd gaps
- **Workload:** shows who is overloaded or quiet, and suggests same-time moves for the owner to approve
- **Alerts and a morning summary:** reused payment references, overbooking, repeat no-shows, slots held
  without paying, late verifications, unusual booking numbers
- Dynamic pre-booking forms per service
- Deposits, "I've paid" claims, admin ✅/❌ verify buttons, auto-release of unpaid holds
- Reminders before bookings, payment nudges, audit log of every change
- The AI can't approve payments, change roles, create vouchers or cancel other people's bookings by
  itself: it asks, and the staff member or admin presses **Confirm**
- Claude **or a free local model** (Ollama / LM Studio)

> Status: v0, Telegram only. See `PLAN.md` for design, schema and roadmap.

## Quick start (5 minutes, no Google account needed)

```bash
pip install -e ".[dev]"
python -m pytest -q                     # no network
python -m bookbot chat --demo --as cust # talk to the agent in the terminal
```

In the terminal chat, `/as admin`, `/as amy` (staff) or `/as cust2` switches user, and `/tick`
runs the minute job (reminders, expiries). Needs an LLM (below).

**No LLM?** Use the [browser demo](https://jiayuezyn.github.io/bookbot/demo/). It runs this repo's
Python in the page, with buttons instead of typed messages.

## LLM: Claude or local

| | Setup |
|---|---|
| Claude (best quality) | `ant auth login` (or set `ANTHROPIC_API_KEY`); `LLM_PROVIDER=anthropic` |
| Local, free tokens | Install [Ollama](https://ollama.com), `ollama pull qwen3:8b`; `LLM_PROVIDER=openai_compat`, `LLM_BASE_URL=http://localhost:11434/v1`, `LLM_MODEL=qwen3:8b` |

The booking rules are code, not prompt, so a weak model's wrong guess is refused instead of saved.
It can still be clumsy to talk to. In our live test (`scripts/smoke_chat.py`, 10 messages, 4 outcome
checks), llama3.1 8B is **not good enough for real customers**: in the last three runs it handled leave
and vouchers but never finished the room booking, and made up booking ids (which were refused). Use a
stronger model. Claude hasn't been put through this test yet.

## Real setup (Telegram + Google Sheet)

1. **Bot:** message @BotFather → `/newbot` → copy the token. Get your own id from @userinfobot.
2. **Sheet:** create an empty Google Sheet. In Google Cloud, create a service account, enable the
   Sheets API, and download its JSON key as `service_account.json`. Share the sheet with the
   service account's email (Editor).
3. `python -m bookbot setup` → writes `.env`.
4. `python -m bookbot init-sheet --demo` → creates the tabs (+ demo services you can edit).
5. `python -m bookbot run` → message your bot `/start`.

Then edit the `resources`, `hours`, `forms`, `vouchers` and `settings` tabs in the sheet like any
spreadsheet. Promote staff by chatting to the bot as admin ("make Amy staff") or by editing the
`users` tab.

### Who can see what

Google Sheets can't hide rows per person, so **only the owner/admins and the service account
get the sheet**. Everyone else only ever talks to the bot, which enforces row-level access:

- **customer:** own bookings only
- **staff:** bookings and schedule of the resources they own
- **admin:** everything (payments, vouchers, roles, reports)

### Workload and alerts

These are plain rules in `services/insights.py`, not AI guesses, so each result comes with its reason.

- To let people cover for each other, give them the same `group` in the `resources` tab (e.g. `Haircut`).
- "Overloaded" means at least 85% of open hours are booked and "quiet" means 30% or less. Change
  `busy_percent` and `quiet_percent` by chat or in the `settings` tab.
- The morning summary goes to admins at 8:00. Set `digest_hour` to another hour, or `off`.
- The booking-numbers alert starts after about five weeks of history.

### How the AI is kept safe

The design follows [vertebra](https://github.com/jiayuezyn/vertebra), written natively in Python
(there is no dependency on it):

- **One owner.** Every change to an existing booking goes through one table of allowed moves
  (`MOVES` in `services/bookings.py`). A paid booking can't be "claimed" again.
- **Same door for everyone.** The AI calls the same functions as the buttons, with the permissions of
  the person it is talking to.
- **A person confirms.** Customer names, notes and payment references reach the admin's AI too, and
  could contain instructions. Risky actions therefore wait for a button press, and the message shows
  facts from the sheet, not the AI's wording.
- **Audit.** The `via` column shows `agent` (the AI did it), `agent+confirmed` (the AI asked, a person
  pressed Confirm) or blank (a button or the minute job).

Upgrading an existing sheet: run `python -m bookbot init-sheet` once to add the new columns
(`bookings.hold_until`, `audit.via`, `resources.group`) and tabs (`packages`, `purchases`).

## WhatsApp

Planned, same agent. For testing, Meta's WhatsApp Cloud API gives a free test number that can
message up to 5 allowlisted phones. Production needs a verified business number, per-message fees,
and a public HTTPS webhook (a tunnel such as cloudflared works for a local install).
Unofficial WhatsApp-Web libraries avoid the webhook but risk the number being banned; don't use
them for a real business.

## Packaging

- **Developers:** `pip install` + `python -m bookbot setup`.
- **Non-technical owners (planned):** a PyInstaller `bookbot.exe` that runs the setup wizard on
  first start, used together with the Ollama Windows installer for a free local model. Model
  weights stay outside the .exe (they're gigabytes and Ollama manages updates).

## Extending

Read `AGENTS.md`. It's written for coding agents (Claude Code, opencode, pi…) and humans alike:
the layers, the permission rule, and the recipe for adding a feature or channel.

The website and demo live in `site/`. Build them with `python scripts/build_site.py`, then preview with
`python -m http.server -d dist/site`.

To test a real conversation with your chosen model, run `python scripts/smoke_chat.py -v`.

## License

MIT
