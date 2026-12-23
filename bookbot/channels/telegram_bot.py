"""Telegram channel: chat -> agent, admin buttons, and the every-minute tick."""

import asyncio
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from ..agent.agent import Agent
from ..agent.tools import press_button
from ..config import Config
from ..context import Ctx
from ..policy import Principal
from ..services import reminders, users

log = logging.getLogger(__name__)
CHANNEL = "telegram"
MAX_LEN = 4000  # Telegram hard limit is 4096


class TelegramChannel:
    def __init__(self, cfg: Config, store, agent: Agent):
        self.cfg, self.store, self.agent = cfg, store, agent

    def _who(self, ctx: Ctx, update: Update) -> Principal:
        u = update.effective_user
        return users.identify(ctx, CHANNEL, str(u.id), u.full_name, self.cfg.admin_telegram_ids)

    async def _flush(self, bot, ctx: Ctx) -> None:
        if not ctx.outbox:
            return
        chats = {u["id"]: u["channel_user_id"] for u in self.store.all("users") if u["channel"] == CHANNEL}
        for n in ctx.outbox:
            chat_id = chats.get(n.user_id)
            if not chat_id:
                continue  # user is on another channel (or a demo user)
            markup = InlineKeyboardMarkup([[InlineKeyboardButton(l, callback_data=d) for l, d in n.actions]]) if n.actions else None
            try:
                await bot.send_message(chat_id=chat_id, text=n.text[:MAX_LEN], reply_markup=markup)
            except Exception:
                log.exception("notify %s failed", n.user_id)
        ctx.outbox.clear()

    async def _ask_agent(self, update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
        ctx = Ctx(self.store)
        p = await asyncio.to_thread(self._who, ctx, update)
        await context.bot.send_chat_action(update.effective_chat.id, "typing")
        try:
            answer = await asyncio.to_thread(self.agent.reply, ctx, p, text)
        except Exception:
            log.exception("agent failed")
            answer = "Sorry, the assistant is unavailable right now. Please try again in a minute."
        await update.effective_message.reply_text(answer[:MAX_LEN])
        await self._flush(context.bot, ctx)

    async def on_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        ctx = Ctx(self.store)
        p = await asyncio.to_thread(self._who, ctx, update)
        hints = {
            "customer": "Ask me for free slots, book, reschedule, cancel or tell me you've paid.",
            "staff": "Ask for your schedule, add leave, or mark sessions done.",
            "admin": "Ask anything: today's schedule, who hasn't paid, create a promo, change roles…",
        }
        name = ctx.settings()["business_name"]
        await update.effective_message.reply_text(f"Hi {p.name}! I'm {name}'s assistant ({p.role}). {hints[p.role]}")

    async def on_reset(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        p = await asyncio.to_thread(self._who, Ctx(self.store), update)
        self.agent.reset(p.user_id)
        await update.effective_message.reply_text("Conversation cleared.")

    async def on_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._ask_agent(update, context, update.effective_message.text)

    async def on_photo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        ctx = Ctx(self.store)
        p = await asyncio.to_thread(self._who, ctx, update)
        admins = [u["channel_user_id"] for u in self.store.all("users") if u["role"] == "admin" and u["channel"] == CHANNEL]
        for chat_id in admins:  # admins see the proof themselves; the LLM never judges it
            try:
                await context.bot.send_photo(chat_id, msg.photo[-1].file_id,
                                             caption=f"Photo from {p.name} ({p.user_id}): {msg.caption or ''}"[:1000])
            except Exception:  # an admin who blocked the bot must not break the customer's chat
                log.exception("photo to admin %s failed", chat_id)
        await self._ask_agent(update, context, f"[I sent a photo, e.g. a payment receipt] {msg.caption or ''}")

    async def on_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        await q.answer()
        ctx = Ctx(self.store)
        p = await asyncio.to_thread(self._who, ctx, update)
        result = await asyncio.to_thread(press_button, ctx, p, q.data or "")
        await q.edit_message_text(f"{q.message.text}\n→ {result} by {p.name}")
        await self._flush(context.bot, ctx)

    async def on_tick(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        ctx = Ctx(self.store)
        try:
            await asyncio.to_thread(reminders.tick, ctx)
        except Exception:
            log.exception("tick failed")
        await self._flush(context.bot, ctx)

    def run(self) -> None:
        if not self.cfg.telegram_token:
            raise SystemExit("TELEGRAM_BOT_TOKEN is not set. Run: python -m bookbot setup")
        app = Application.builder().token(self.cfg.telegram_token).concurrent_updates(True).build()
        # Private chats only: in a group, an admin's answers would be readable by everyone in it.
        # New messages only: editing an old message must not run it again.
        private = filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE
        app.add_handler(CommandHandler("start", self.on_start, private))
        app.add_handler(CommandHandler("reset", self.on_reset, private))
        app.add_handler(CallbackQueryHandler(self.on_button))
        app.add_handler(MessageHandler(private & filters.PHOTO, self.on_photo))
        app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, self.on_text))
        app.job_queue.run_repeating(self.on_tick, interval=60, first=10)
        log.info("bookbot running on Telegram")
        app.run_polling()
