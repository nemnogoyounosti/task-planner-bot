from typing import Any

from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


class TaskAction(CallbackData, prefix="task"):
    action: str  # "done", "del", "reopen"
    task_id: int
    filter_mode: str = "all"


class FilterAction(CallbackData, prefix="flt"):
    mode: str  # "all", "today", "week"


def main_menu_kb() -> ReplyKeyboardMarkup:
    """Главное меню внизу экрана Telegram."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="📋 Мои задачи"),
                KeyboardButton(text="✅ Выполненные"),
            ],
            [
                KeyboardButton(text="🤖 Сводка дня"),
                KeyboardButton(text="🧹 Очистить чат"),
            ],
            [
                KeyboardButton(text="❓ Помощь"),
                KeyboardButton(text="📤 Поделиться ботом"),
            ],
        ],
        resize_keyboard=True,
        input_field_placeholder="Напиши или надиктуй задачу / команду...",
    )


def tasks_inline_kb(
    tasks: list[dict[str, Any]],
    filter_mode: str = "all",
    show_filters: bool = True,
) -> InlineKeyboardMarkup | None:
    """Кнопки под списком активных задач: фильтры сверху + сквозная нумерация 1, 2, 3..."""
    rows: list[list[InlineKeyboardButton]] = []

    if show_filters:
        def _lbl(mode: str, title: str) -> str:
            return f"• {title} •" if filter_mode == mode else title

        rows.append(
            [
                InlineKeyboardButton(
                    text=_lbl("all", "Все"),
                    callback_data=FilterAction(mode="all").pack(),
                ),
                InlineKeyboardButton(
                    text=_lbl("today", "Сегодня"),
                    callback_data=FilterAction(mode="today").pack(),
                ),
                InlineKeyboardButton(
                    text=_lbl("week", "7 дней"),
                    callback_data=FilterAction(mode="week").pack(),
                ),
            ]
        )

    for idx, task in enumerate(tasks[:10], start=1):
        short_title = task["title"]
        if len(short_title) > 25:
            short_title = short_title[:22] + "..."
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✅ {idx}. {short_title}",
                    callback_data=TaskAction(
                        action="done",
                        task_id=task["id"],
                        filter_mode=filter_mode,
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text="🗑",
                    callback_data=TaskAction(
                        action="del",
                        task_id=task["id"],
                        filter_mode=filter_mode,
                    ).pack(),
                ),
            ]
        )

    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def done_inline_kb(tasks: list[dict[str, Any]]) -> InlineKeyboardMarkup | None:
    """Кнопки под списком выполненных задач: вернуть задачу обратно в активные."""
    if not tasks:
        return None

    rows: list[list[InlineKeyboardButton]] = []
    for idx, task in enumerate(tasks[:8], start=1):
        short_title = task["title"]
        if len(short_title) > 25:
            short_title = short_title[:22] + "..."
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"↩️ Вернуть {idx}. {short_title}",
                    callback_data=TaskAction(action="reopen", task_id=task["id"]).pack(),
                ),
                InlineKeyboardButton(
                    text="🗑",
                    callback_data=TaskAction(action="del", task_id=task["id"], filter_mode="done").pack(),
                ),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def reminder_inline_kb(task_id: int) -> InlineKeyboardMarkup:
    """Кнопки прямо под уведомлением-напоминанием."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Выполнено",
                    callback_data=TaskAction(action="done", task_id=task_id, filter_mode="reminder").pack(),
                ),
                InlineKeyboardButton(
                    text="🗑 Удалить",
                    callback_data=TaskAction(action="del", task_id=task_id, filter_mode="reminder").pack(),
                ),
            ]
        ]
    )


def share_bot_inline_kb(bot_username: str) -> InlineKeyboardMarkup:
    """Кнопка для мгновенной пересылки ссылки на бота друзьям внутри Telegram."""
    from urllib.parse import quote

    bot_url = f"https://t.me/{bot_username}"
    share_text = (
        "Попробуй классного AI-планировщика дел! "
        "Понимает голосовые и текст, сам сортирует задачи по календарю и присылает напоминания."
    )
    share_url = f"https://t.me/share/url?url={quote(bot_url, safe='')}&text={quote(share_text, safe='')}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📨 Отправить другу в Telegram", url=share_url)],
            [InlineKeyboardButton(text="🔗 Открыть ссылку на бота", url=bot_url)],
        ]
    )
