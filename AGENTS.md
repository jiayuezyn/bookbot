# Notes for coding agents (Claude Code, opencode, pi, Codex…)

Read `PLAN.md` first. Then follow these rules when extending bookbot.

## Layers (don't skip them)

```
channels/*  → identity (Principal) from the chat platform, then calls the agent or services
agent/*     → LLM loop; tools are thin wrappers that call services
services/*  → ALL business rules + permission checks + audit + notifications
store/*     → rows of strings in/out (Google Sheet or memory); no logic
```

- **Permissions live in services**, via `policy.require*` / `can_manage`. Tool role lists only
  hide tools; they are not the security boundary.
- **Identity never comes from the LLM.** Services take `p: Principal` built by the channel.
  Never add a tool parameter like `as_user` / `role`.
- **Bookings change only through `_move`** in `services/bookings.py`. A new kind of change is a new
  row in `MOVES`. A test fails if another file updates the bookings table.
- **Risky tools set `confirm=`** in `agent/tools.py` (money, roles, other people's bookings): the LLM
  can only ask, `press_button` runs it. Buttons on every channel go through `press_button`.
- **Every write calls `ctx.audit(...)`.** Messages to other people go through `ctx.notify(...)`
  / `ctx.notify_admins(...)`; channels flush the outbox.
- **Check-then-write** (slot availability, voucher use) must hold `context.write_lock` and
  read with `fresh=True`: Sheets has no transactions, and reads are cached.
- New sheet column → add it to `store/base.TABLES`, `demo.py`, and existing sheets via
  `python -m bookbot init-sheet` (it only rewrites headers; add the column at the END).
- Timestamps: ISO with offset in the business timezone (`ctx.stamp()`, `fmt_dt`).

## Adding a feature (recipe)

1. Service function `def thing(ctx: Ctx, p: Principal, ...) -> dict` in `services/`, raising
   `BookbotError` (user-safe message) or `Forbidden`.
2. Test it in `tests/` with the in-memory demo store and the fixed clock (`conftest.py`).
3. Expose it as a `Tool(...)` in `agent/tools.py` with the narrowest role list.
4. If it needs a scheduled action, add it to `services/reminders.tick` (runs every minute).
5. Run `python -m pytest -q`. If you touched `site/` or a service the demo uses,
   rebuild with `python scripts/build_site.py` and click through the demo.

## Adding a channel (e.g. WhatsApp)

Copy `channels/telegram_bot.py`: map the sender to `users.identify(ctx, "<channel>", sender_id, name)`,
call `agent.reply`, then deliver `ctx.outbox` to users whose `channel` matches. Buttons
(`Notification.actions`) map to interactive replies where the platform has them; pass the pressed
value to `press_button`. Answer private chats only, or an admin's data leaks into groups.
