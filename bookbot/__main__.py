"""python -m bookbot [run|chat|setup|init-sheet]"""

import argparse
import logging
from pathlib import Path

from .config import Config


def cmd_run(cfg: Config, _args) -> None:
    from .agent.agent import Agent
    from .channels.telegram_bot import TelegramChannel

    store = cfg.make_store()
    TelegramChannel(cfg, store, Agent(cfg.make_provider())).run()


def cmd_chat(cfg: Config, args) -> None:
    """Talk to the agent in the terminal as a demo user. No Telegram, no Sheet needed."""
    from .agent.agent import Agent
    from .agent.tools import press_button
    from .context import Ctx
    from .demo import demo_store
    from .services import reminders, users

    store = demo_store() if args.demo else cfg.make_store()
    agent = Agent(cfg.make_provider())
    print(f"Chatting as '{args.as_user}'. Commands: /as <admin|amy|cust|cust2>, /press <button>, /tick, /quit")
    who = args.as_user
    while True:
        try:
            text = input(f"[{who}] > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text == "/quit":
            break
        if text.startswith("/as "):
            who = text[4:].strip()
            continue
        ctx = Ctx(store)
        if text == "/tick":
            print(f"tick: {reminders.tick(ctx)} action(s)")
        elif text.startswith("/press "):
            print(press_button(ctx, users.identify(ctx, "console", who, who), text[7:].strip()))
        else:
            p = users.identify(ctx, "console", who, who)
            print(agent.reply(ctx, p, text))
        for n in ctx.outbox:
            print(f"  📨 to {n.user_id}: {n.text}" + "".join(f"\n     {name}: /press {data}" for name, data in n.actions))


def cmd_init_sheet(cfg: Config, args) -> None:
    """Create every tab with its header row (+ optional demo rows) in the configured spreadsheet."""
    import gspread

    from .demo import DEMO_DATA
    from .store.base import TABLES

    sh = gspread.service_account(filename=cfg.google_credentials).open_by_key(cfg.sheet_id)
    existing = {ws.title: ws for ws in sh.worksheets()}
    for table, header in TABLES.items():
        ws = existing.get(table) or sh.add_worksheet(title=table, rows=200, cols=len(header))
        if ws.col_count < len(header):  # a newer bookbot added columns
            ws.resize(cols=len(header))
        if ws.row_values(1) != header:
            ws.update(range_name="A1", values=[header], value_input_option="RAW")
        if args.demo and table in DEMO_DATA and len(ws.get_all_values()) <= 1:
            rows = [[str(r.get(c, "")) for c in header] for r in DEMO_DATA[table]]
            ws.append_rows(rows, value_input_option="RAW")
        print(f"✓ {table}")
    print("Done. Share the sheet ONLY with the service account and admins.")


def cmd_setup(_cfg: Config, _args) -> None:
    """Interactive wizard that writes .env."""
    def ask(q, default=""):
        a = input(f"{q}" + (f" [{default}]" if default else "") + ": ").strip()
        return a or default

    if Path(".env").exists() and ask(".env already exists. Overwrite it? (y/n)", "n").lower() != "y":
        return
    print("bookbot setup — press Enter to accept defaults.\n")
    env = {
        "TELEGRAM_BOT_TOKEN": ask("Telegram bot token (from @BotFather)"),
        "ADMIN_TELEGRAM_IDS": ask("Admin Telegram user ids, comma-separated (ask @userinfobot)"),
        "STORE": ask("Storage: sheets or memory", "sheets"),
    }
    if env["STORE"] == "sheets":
        env["SHEET_ID"] = ask("Google Sheet id (the long part of the sheet URL)")
        env["GOOGLE_CREDENTIALS_FILE"] = ask("Service account JSON file", "service_account.json")
    provider = ask("LLM: 'anthropic' (Claude API) or 'openai_compat' (local Ollama / LM Studio)", "anthropic")
    env["LLM_PROVIDER"] = provider
    if provider == "openai_compat":
        env["LLM_BASE_URL"] = ask("Base URL", "http://localhost:11434/v1")
        env["LLM_MODEL"] = ask("Model name", "qwen3:8b")
    else:
        env["LLM_MODEL"] = ask("Claude model", "claude-opus-5-5")
        env["LLM_EFFORT"] = ask("Effort (low/medium/high)", "low")
        print("  Credentials: run `ant auth login`, or set ANTHROPIC_API_KEY in your environment.")
    Path(".env").write_text("".join(f"{k}={v}\n" for k, v in env.items() if v), encoding="utf-8")
    Path(".env").chmod(0o600)  # it holds the bot token
    print("\nWrote .env. Next: python -m bookbot init-sheet --demo  then  python -m bookbot run")


def main() -> None:
    parser = argparse.ArgumentParser(prog="bookbot")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("run", help="start the Telegram bot (default)")
    chat = sub.add_parser("chat", help="chat in the terminal")
    chat.add_argument("--as", dest="as_user", default="cust", help="admin | amy | cust | cust2")
    chat.add_argument("--demo", action="store_true", help="use in-memory demo data")
    init = sub.add_parser("init-sheet", help="create tabs + headers in the Google Sheet")
    init.add_argument("--demo", action="store_true", help="also add demo resources/hours/forms/vouchers")
    sub.add_parser("setup", help="interactive .env wizard")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO if args.cmd in ("run", None) else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = Config.from_env()
    {"run": cmd_run, None: cmd_run, "chat": cmd_chat, "init-sheet": cmd_init_sheet, "setup": cmd_setup}[args.cmd](cfg, args)


if __name__ == "__main__":
    main()
