import asyncio
import html
import io
import logging
from datetime import datetime
from typing import Any

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import BotCommand, CallbackQuery, Message

import ai_service
import db
from config import PORT, TELEGRAM_BOT_TOKEN, now_local
from keyboards import (
    FilterAction,
    TaskAction,
    done_inline_kb,
    main_menu_kb,
    reminder_inline_kb,
    share_bot_inline_kb,
    tasks_inline_kb,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("task_bot")

router = Router()

PRIORITY_ICON = {
    "high": "🔴",
    "medium": "🟡",
    "low": "🟢",
}

FILTER_TITLES = {
    "all": "Все активные задачи (по календарю)",
    "today": "Задачи на сегодня",
    "week": "Задачи на ближайшие 7 дней",
}

# Краткое описание на стартовом экране (до нажатия «Запустить»)
BOT_DESCRIPTION = (
    "🎙 Умный AI-планировщик дел на базе Gemini.\n\n"
    "Что я умею:\n"
    "• Превращаю голосовые и текст в задачи с датами и приоритетами\n"
    "• Сам сортирую дела по календарю (с учётом дней недели и года)\n"
    "• Понимаю перенос, закрытие и удаление задач голосом\n"
    "• Присылаю напоминания по времени и подсвечиваю просрочку\n"
    "• Поддерживаю повторяющиеся дела, фильтры и AI-сводку дня\n\n"
    "Нажми «Запустить», чтобы начать!"
)

BOT_SHORT_DESCRIPTION = (
    "AI-планировщик: голос и текст -> задачи по календарю, напоминания, повторы и сводка дня."
)


def _is_overdue(due_at: str | None) -> bool:
    """Проверяет, просрочена ли задача."""
    if not due_at:
        return False
    try:
        dt = datetime.strptime(due_at[:16], "%Y-%m-%d %H:%M")
        return dt < now_local()
    except ValueError:
        return False


async def send_tracked(message: Message, text: str, **kwargs: Any) -> Message:
    """Отправляет ответ и запоминает ID сообщений, чтобы кнопка «Очистить чат» могла убрать их."""
    user_id = message.from_user.id
    await db.track_chat_message(user_id, message.message_id)
    sent = await message.answer(text, **kwargs)
    await db.track_chat_message(user_id, sent.message_id)
    return sent


def format_tasks_text(
    tasks: list[dict[str, Any]],
    done: bool = False,
    filter_mode: str = "all",
) -> str:
    """Форматирует список задач со сквозной нумерацией 1, 2, 3..., просрочкой и повторами."""
    if not tasks:
        if done:
            return "✅ <b>Выполненных задач пока нет.</b>"
        if filter_mode == "today":
            return "🎉 <b>На сегодня задач нет!</b>\nПереключи фильтр на «7 дней» или «Все», чтобы увидеть остальные дела."
        if filter_mode == "week":
            return "📭 <b>На ближайшие 7 дней задач нет.</b>\nПереключи фильтр на «Все» или надиктуй новые планы."
        return (
            "📭 <b>Активных задач пока нет.</b>\n\n"
            "Просто напиши мне или запиши голосовое, например:\n"
            "<i>«Завтра в 10:00 созвон с клиентом, каждую пятницу в 18:00 отправлять отчёт»</i>"
        )

    if done:
        header = "✅ <b>Выполненные задачи (последние):</b>\n\n"
    else:
        title = FILTER_TITLES.get(filter_mode, FILTER_TITLES["all"])
        header = f"📋 <b>{title}:</b>\n\n"

    lines = [header]
    for idx, task in enumerate(tasks, start=1):
        icon = "☑️" if done else PRIORITY_ICON.get(task["priority"], "🟡")
        title = html.escape(task["title"])
        deadline = f" — <i>{html.escape(task['deadline'])}</i>" if task.get("deadline") else ""

        badges: list[str] = []
        if not done and _is_overdue(task.get("due_at")):
            badges.append("⚠️ <b>Просрочено</b>")
        rec = task.get("recurrence")
        if rec in db.RECURRENCE_LABELS:
            badges.append(f"🔁 {db.RECURRENCE_LABELS[rec]}")

        badge_str = f" ({', '.join(badges)})" if badges else ""
        lines.append(f"<b>{idx}.</b> {icon} {title}{deadline}{badge_str}")

    if done:
        lines.append("\n<i>Случайно закрыл? Нажми «↩️ Вернуть» под списком.</i>")
    else:
        lines.append("\n<i>Нажми ✅ чтобы выполнить, 🗑 чтобы удалить, или скажи голосом, что изменить.</i>")

    return "\n".join(lines)


async def setup_bot_profile(bot: Bot) -> None:
    """Устанавливает описание, короткое описание и меню команд бота в Telegram."""
    try:
        await bot.set_my_description(BOT_DESCRIPTION)
        await bot.set_my_short_description(BOT_SHORT_DESCRIPTION)
        await bot.set_my_commands(
            [
                BotCommand(command="tasks", description="📋 Активные задачи (Все / Сегодня / 7 дней)"),
                BotCommand(command="done", description="✅ Выполненные задачи и возврат"),
                BotCommand(command="summary", description="🤖 AI-сводка дня"),
                BotCommand(command="reset", description="🧹 Очистить чат и память диалога"),
                BotCommand(command="share", description="📤 Поделиться ссылкой на бота"),
                BotCommand(command="help", description="❓ Подробная инструкция по всем функциям"),
            ]
        )
        logger.info("Описание и меню команд бота обновлены в Telegram.")
    except Exception as exc:
        logger.warning("Не удалось обновить профиль бота: %s", exc)


async def reminder_loop(bot: Bot) -> None:
    """Фоновая задача: каждые 30 секунд проверяет задачи с точным временем и шлёт напоминания."""
    logger.info("Фоновый планировщик напоминаний запущен.")
    while True:
        try:
            due_tasks = await db.get_due_reminders(lead_minutes=15)
            for task in due_tasks:
                icon = PRIORITY_ICON.get(task["priority"], "🟡")
                title = html.escape(task["title"])
                dl = f"\n🕒 <i>{html.escape(task['deadline'])}</i>" if task.get("deadline") else ""
                rec = task.get("recurrence")
                rec_line = f"\n🔁 Повтор: {db.RECURRENCE_LABELS[rec]}" if rec in db.RECURRENCE_LABELS else ""
                text = f"⏰ <b>Напоминание!</b>\n\n{icon} <b>{title}</b>{dl}{rec_line}"
                try:
                    sent = await bot.send_message(
                        chat_id=task["user_id"],
                        text=text,
                        reply_markup=reminder_inline_kb(task["id"]),
                    )
                    await db.track_chat_message(task["user_id"], sent.message_id)
                except Exception as send_err:
                    logger.warning("Не удалось отправить напоминание пользователю %s: %s", task["user_id"], send_err)
                await db.mark_reminded(task["id"])
        except Exception as exc:
            logger.exception("Ошибка в цикле напоминаний: %s", exc)

        await asyncio.sleep(30)


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    name = html.escape(message.from_user.first_name or "друг")
    text = (
        f"Привет, <b>{name}</b>! 👋\n\n"
        "Я твой <b>AI-планировщик дел</b>. Со мной можно общаться как с живым помощником — текстом или голосовыми.\n\n"
        "<b>Коротко, что я умею:</b>\n"
        "🎙 <b>Добавлять задачи</b> — диктуй сразу несколько дел с датами и временем.\n"
        "✏️ <b>Управлять голосом</b> — переноси, закрывай и удаляй задачи одной фразой.\n"
        "⏰ <b>Напоминать вовремя</b> — пришлю уведомление за 15 минут и отмечу просрочку.\n"
        "🔁 <b>Повторять дела</b> — ежедневные, еженедельные и ежемесячные задачи.\n"
        "🤖 <b>Делать сводку дня</b> — подскажу, с чего лучше начать.\n\n"
        "Попробуй прямо сейчас или нажми <b>«❓ Помощь»</b>, чтобы увидеть примеры всех команд!"
    )
    await send_tracked(message, text, reply_markup=main_menu_kb())


@router.message(Command("help"))
@router.message(F.text == "❓ Помощь")
async def cmd_help(message: Message) -> None:
    text = (
        "📖 <b>Полная инструкция по всем возможностям бота</b>\n\n"
        "<b>1. Добавление задач (текст и голос) 🎙</b>\n"
        "Просто напиши или надиктуй дела своими словами — можно сразу несколько в одном сообщении.\n"
        "<i>Пример: «Завтра в 10:00 созвон с клиентом, 20 января сходить к врачу и купить кофе»</i>\n\n"
        "<b>2. Умный календарь и сквозная нумерация 📅</b>\n"
        "Бот понимает <i>«сегодня», «завтра», «в воскресенье», «через неделю», «через полгода»</i> и сам переносит прошедшие даты на следующий год. Ближайшие дела всегда сверху, а номера 1, 2, 3... обновляются без пропусков.\n\n"
        "<b>3. Управление задачами голосом и текстом ✏️</b>\n"
        "Не обязательно искать кнопку — просто скажи боту:\n"
        "• <i>«Перенеси созвон на пятницу в 14:00»</i>\n"
        "• <i>«Я уже сдал макет, закрой задачу»</i>\n"
        "• <i>«Удали задачу про кофе»</i> или <i>«Удали 2 задачу»</i>\n\n"
        "<b>4. Автоматические напоминания и просрочка ⏰</b>\n"
        "Если ты указал точное время (например, <i>«в 15:00»</i>), бот сам пришлёт уведомление за 15 минут до начала. Если срок уже прошёл, задача подсветится значком ⚠️ <b>Просрочено</b>.\n\n"
        "<b>5. Повторяющиеся задачи 🔁</b>\n"
        "Скажи: <i>«Каждый день в 9:00 пить витамины»</i>, <i>«Каждую пятницу в 18:00 отчёт»</i> или <i>«Каждый месяц 1 числа оплатить интернет»</i>. Когда нажмёшь ✅, задача сама перенесётся на следующий срок.\n\n"
        "<b>6. Фильтры и возврат задач 🔍</b>\n"
        "• В <b>«📋 Мои задачи»</b> переключай вид: <b>Все / Сегодня / 7 дней</b>.\n"
        "• В <b>«✅ Выполненные»</b> можно нажать <b>«↩️ Вернуть»</b>, если закрыл задачу случайно.\n\n"
        "<b>7. Сводка дня, вопросы и очистка чата 🤖</b>\n"
        "• <b>«🤖 Сводка дня»</b> — AI выберет главные дела на сейчас.\n"
        "• Можешь просто спросить: <i>«С чего мне лучше начать?»</i> — бот ответит с учётом твоих задач.\n"
        "• <b>«🧹 Очистить чат»</b> (/reset) — уберёт переписку и очистит память диалога, <b>не удаляя твои задачи</b>.\n"
        "• <b>«📤 Поделиться ботом»</b> (/share) — выдаст готовую ссылку и кнопку, чтобы в один клик отправить бота другу."
    )
    await send_tracked(message, text, reply_markup=main_menu_kb())


@router.message(Command("share"))
@router.message(F.text == "📤 Поделиться ботом")
async def cmd_share(message: Message) -> None:
    me = await message.bot.get_me()
    username = me.username or ""
    bot_url = f"https://t.me/{username}"
    text = (
        "📤 <b>Поделиться планировщиком с другом</b>\n\n"
        f"Прямая ссылка на бота:\n<code>{html.escape(bot_url)}</code>\n\n"
        "Нажми на кнопку ниже, чтобы сразу выбрать контакт в Telegram и отправить приглашение, "
        "или просто скопируй ссылку выше!"
    )
    await send_tracked(message, text, reply_markup=share_bot_inline_kb(username))


@router.message(Command("tasks"))
@router.message(F.text == "📋 Мои задачи")
async def cmd_tasks(message: Message) -> None:
    tasks = await db.get_tasks(message.from_user.id, done=False, filter_mode="all")
    await send_tracked(
        message,
        format_tasks_text(tasks, done=False, filter_mode="all"),
        reply_markup=tasks_inline_kb(tasks, filter_mode="all", show_filters=True),
    )


@router.message(Command("done"))
@router.message(F.text == "✅ Выполненные")
async def cmd_done(message: Message) -> None:
    tasks = await db.get_tasks(message.from_user.id, done=True, limit=15)
    await send_tracked(
        message,
        format_tasks_text(tasks, done=True),
        reply_markup=done_inline_kb(tasks),
    )


@router.message(Command("summary"))
@router.message(F.text == "🤖 Сводка дня")
async def cmd_summary(message: Message) -> None:
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    tasks = await db.get_tasks(message.from_user.id, done=False, filter_mode="all")
    try:
        summary = await ai_service.build_daily_summary(tasks)
        await send_tracked(message, f"🤖 <b>Сводка дня:</b>\n\n{html.escape(summary)}")
    except Exception as exc:
        logger.exception("Ошибка при генерации сводки: %s", exc)
        await send_tracked(message, "Не удалось получить сводку от AI. Попробуй через пару секунд.")


@router.message(Command("reset"))
@router.message(F.text == "🧹 Очистить чат")
async def cmd_clear_chat(message: Message) -> None:
    """Очищает память диалога AI и удаляет сообщения в чате, сохраняя все задачи."""
    user_id = message.from_user.id
    chat_id = message.chat.id

    await db.clear_history(user_id)

    tracked_ids = set(await db.get_tracked_message_ids(user_id))
    recent_start = max(1, message.message_id - 60)
    recent_ids = set(range(recent_start, message.message_id + 1))
    ids_to_delete = sorted(tracked_ids | recent_ids, reverse=True)

    for i in range(0, len(ids_to_delete), 100):
        chunk = ids_to_delete[i : i + 100]
        try:
            await message.bot.delete_messages(chat_id=chat_id, message_ids=chunk)
        except TelegramBadRequest:
            for msg_id in chunk:
                try:
                    await message.bot.delete_message(chat_id=chat_id, message_id=msg_id)
                except Exception:
                    pass
        except Exception:
            pass

    await db.clear_tracked_messages(user_id)

    notice = await message.answer(
        "🧹 Чат и память диалога очищены. Все твои задачи сохранены — нажми «📋 Мои задачи», чтобы посмотреть список.",
        reply_markup=main_menu_kb(),
    )
    await db.track_chat_message(user_id, notice.message_id)


@router.callback_query(FilterAction.filter())
async def on_filter_change(callback: CallbackQuery, callback_data: FilterAction) -> None:
    user_id = callback.from_user.id
    mode = callback_data.mode
    tasks = await db.get_tasks(user_id, done=False, filter_mode=mode)
    await callback.answer()
    try:
        await callback.message.edit_text(
            format_tasks_text(tasks, done=False, filter_mode=mode),
            reply_markup=tasks_inline_kb(tasks, filter_mode=mode, show_filters=True),
        )
    except TelegramBadRequest:
        pass


@router.callback_query(TaskAction.filter())
async def on_task_action(callback: CallbackQuery, callback_data: TaskAction) -> None:
    user_id = callback.from_user.id
    mode = callback_data.filter_mode

    if callback_data.action == "done":
        ok, next_deadline = await db.mark_task_done(user_id, callback_data.task_id)
        if ok and next_deadline:
            toast = f"Выполнено! Повтор создан на {next_deadline} 🔁"
        elif ok:
            toast = "Задача выполнена! 🎉"
        else:
            toast = "Задача уже закрыта."
    elif callback_data.action == "reopen":
        ok = await db.reopen_task(user_id, callback_data.task_id)
        toast = "Задача возвращена в активные ↩️" if ok else "Не удалось вернуть задачу."
    else:
        ok = await db.delete_task(user_id, callback_data.task_id)
        toast = "Задача удалена 🗑" if ok else "Задача уже удалена."

    await callback.answer(toast)

    # Обновляем сообщение в зависимости от контекста кнопки
    try:
        if mode == "reminder":
            status_text = "✅ <b>Задача выполнена!</b>" if callback_data.action == "done" else "🗑 <b>Задача удалена.</b>"
            await callback.message.edit_text(status_text)
        elif callback_data.action == "reopen" or mode == "done":
            done_tasks = await db.get_tasks(user_id, done=True, limit=15)
            await callback.message.edit_text(
                format_tasks_text(done_tasks, done=True),
                reply_markup=done_inline_kb(done_tasks),
            )
        else:
            active_tasks = await db.get_tasks(user_id, done=False, filter_mode=mode)
            await callback.message.edit_text(
                format_tasks_text(active_tasks, done=False, filter_mode=mode),
                reply_markup=tasks_inline_kb(active_tasks, filter_mode=mode, show_filters=True),
            )
    except TelegramBadRequest:
        pass


async def _handle_ai_result(
    message: Message,
    user_input_for_history: str,
    active_tasks_before: list[dict[str, Any]],
    result: ai_service.AssistantResult,
) -> None:
    """Обрабатывает ответ Gemini: добавляет задачи, управляет существующими или отвечает в диалоге."""
    user_id = message.from_user.id

    await db.save_message(user_id, "user", user_input_for_history)
    await db.save_message(user_id, "assistant", result.reply)

    parts: list[str] = []
    if result.transcript:
        parts.append(f"🎙 <i>«{html.escape(result.transcript)}»</i>")

    if result.intent == "tasks" and result.tasks:
        for item in result.tasks:
            await db.add_task(
                user_id=user_id,
                title=item.title,
                deadline=item.deadline,
                due_at=item.due_at,
                priority=item.priority,
                recurrence=item.recurrence,
            )

        all_active = await db.get_tasks(user_id, done=False, filter_mode="all")
        parts.append(f"✨ {html.escape(result.reply)}")
        parts.append(format_tasks_text(all_active, done=False, filter_mode="all"))

        await send_tracked(
            message,
            "\n\n".join(parts),
            reply_markup=tasks_inline_kb(all_active, filter_mode="all", show_filters=True),
        )
    elif result.intent == "manage" and result.operations:
        applied = 0
        notes: list[str] = []
        for op in result.operations:
            idx = op.task_number - 1
            if idx < 0 or idx >= len(active_tasks_before):
                continue
            target_task = active_tasks_before[idx]
            task_id = target_task["id"]

            if op.op == "done":
                ok, next_dl = await db.mark_task_done(user_id, task_id)
                if ok:
                    applied += 1
                    if next_dl:
                        notes.append(f"🔁 Повторяющаяся задача «{html.escape(target_task['title'])}» перенесена на {html.escape(next_dl)}")
            elif op.op == "delete":
                if await db.delete_task(user_id, task_id):
                    applied += 1
            elif op.op == "update":
                if await db.update_task(
                    user_id=user_id,
                    task_id=task_id,
                    title=op.new_title,
                    deadline=op.new_deadline,
                    due_at=op.new_due_at,
                    priority=op.new_priority,
                    recurrence=op.new_recurrence,
                ):
                    applied += 1

        all_active = await db.get_tasks(user_id, done=False, filter_mode="all")
        prefix = "✏️" if applied > 0 else "ℹ️"
        parts.append(f"{prefix} {html.escape(result.reply)}")
        if notes:
            parts.append("\n".join(notes))
        parts.append(format_tasks_text(all_active, done=False, filter_mode="all"))

        await send_tracked(
            message,
            "\n\n".join(parts),
            reply_markup=tasks_inline_kb(all_active, filter_mode="all", show_filters=True),
        )
    else:
        parts.append(html.escape(result.reply))
        await send_tracked(message, "\n\n".join(parts))


@router.message(F.voice)
async def handle_voice(message: Message) -> None:
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    user_id = message.from_user.id

    try:
        file_info = await message.bot.get_file(message.voice.file_id)
        buffer = io.BytesIO()
        await message.bot.download_file(file_info.file_path, destination=buffer)
        audio_bytes = buffer.getvalue()

        active_tasks = await db.get_tasks(user_id, done=False, filter_mode="all")
        history = await db.get_recent_messages(user_id)
        result = await ai_service.analyze_voice(
            audio_bytes=audio_bytes,
            active_tasks=active_tasks,
            history=history,
            mime_type=message.voice.mime_type or "audio/ogg",
        )
        history_text = f"[Голосовое]: {result.transcript or '(аудио)'}"
        await _handle_ai_result(message, history_text, active_tasks, result)
    except Exception as exc:
        logger.exception("Ошибка обработки голосового: %s", exc)
        await send_tracked(message, "Не удалось разобрать голосовое сообщение. Попробуй ещё раз чуть позже.")


@router.message(F.text)
async def handle_text(message: Message) -> None:
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        return

    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    user_id = message.from_user.id

    try:
        active_tasks = await db.get_tasks(user_id, done=False, filter_mode="all")
        history = await db.get_recent_messages(user_id)
        result = await ai_service.analyze_text(text, active_tasks, history)
        await _handle_ai_result(message, text, active_tasks, result)
    except Exception as exc:
        logger.exception("Ошибка обработки текста: %s", exc)
        await send_tracked(message, "Что-то пошло не так при обращении к AI. Попробуй ещё раз.")


async def start_healthcheck_server(port: int) -> web.AppRunner:
    """Лёгкий HTTP-сервер для облачных платформ (Render / Koyeb / Railway), которым нужен открытый PORT."""
    app = web.Application()

    async def handle_health(_request: web.Request) -> web.Response:
        return web.Response(text="OK: AI Task Planner Bot is running")

    app.router.add_get("/", handle_health)
    app.router.add_get("/health", handle_health)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=port)
    await site.start()
    logger.info("Healthcheck HTTP-сервер запущен на порту %s", port)
    return runner


async def main() -> None:
    await db.init_db()
    bot = Bot(
        token=TELEGRAM_BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    await setup_bot_profile(bot)

    dp = Dispatcher()
    dp.include_router(router)

    health_runner: web.AppRunner | None = None
    if PORT > 0:
        health_runner = await start_healthcheck_server(PORT)

    reminder_task = asyncio.create_task(reminder_loop(bot))
    try:
        me = await bot.get_me()
        logger.info("Бот запущен: @%s (%s)", me.username, me.first_name)
        await dp.start_polling(bot)
    finally:
        reminder_task.cancel()
        if health_runner is not None:
            await health_runner.cleanup()
        await db.close_db()


if __name__ == "__main__":
    asyncio.run(main())
