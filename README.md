# bookbot

**Run a booking business from a chat.** A Google Sheet is the database, Telegram (WhatsApp next)
is the UI, and an AI agent answers admins, staff and customers, each seeing only what their
role allows.

- Book people's time, rooms or machines (with capacity, e.g. 3 washers)
- Weekly hours + overrides: leave, public holidays, maintenance, special opening hours
- Vouchers: % off, fixed amount off, prepaid passes (10-session packages)
- Dynamic pre-booking forms per service
- Deposits, "I've paid" claims, admin ✅/❌ verify buttons, auto-release of unpaid holds
- Reminders before bookings, payment nudges, audit log of every change
- Claude **or a free local model** (Ollama / LM Studio)

> Status: v0, Telegram only. See `PLAN.md` for design, schema and roadmap.

## Quick start (5 minutes, no Google account needed)

```bash
pip install -e ".[dev]"
python -m pytest -q                     # 16 tests, no network
python -m bookbot chat --demo --as cust # talk to the agent in the terminal
```

In the terminal chat, `/as admin`, `/as amy` (staff) or `/as cust2` switches user, and `/tick`
runs the minute job (reminders, expiries). Needs an LLM (below).

## LLM: Claude or local

| | Setup |
|---|---|
| Claude (best quality) | `ant auth login` (or set `ANTHROPIC_API_KEY`); `LLM_PROVIDER=anthropic` |
| Local, free tokens | Install [Ollama](https://ollama.com), `ollama pull qwen3:8b`; `LLM_PROVIDER=openai_compat`, `LLM_BASE_URL=http://localhost:11434/v1`, `LLM_MODEL=qwen3:8b` |

The booking rules are code, not prompt. The model only has to pick the right tool, so mid-size
local models with tool calling work. Bigger models handle messy, mixed-language chats better.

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

## License

MIT
