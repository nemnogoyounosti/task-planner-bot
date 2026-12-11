import calendar
from datetime import datetime, timedelta
from typing import Any
import aiosqlite

from config import DB_PATH

RECURRENCE_LABELS = {
    "daily": "каждый день",
    "weekly": "каждую неделю",
    "monthly": "каждый месяц",
}


def _add_months(dt: datetime, months: int) -> datetime:
    total_months = (dt.month - 1) + months
    year = dt.year + total_months // 12
    month = total_months % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def compute_next_occurrence(due_at: str | None, recurrence: str) -> tuple[str, str]:
    """Вычисляет следующую дату (due_at, deadline) для повторяющейся задачи."""
    now = datetime.now()
    base = now.replace(hour=23, minute=59, second=0, microsecond=0)
    if due_at:
        try:
            base = datetime.strptime(due_at[:16], "%Y-%m-%d %H:%M")
        except ValueError:
            pass

    if recurrence == "daily":
        nxt = base + timedelta(days=1)
        while nxt <= now:
            nxt += timedelta(days=1)
    elif recurrence == "weekly":
        nxt = base + timedelta(days=7)
        while nxt <= now:
            nxt += timedelta(days=7)
    else:  # monthly
        nxt = _add_months(base, 1)
        while nxt <= now:
            nxt = _add_months(nxt, 1)

    next_due = nxt.strftime("%Y-%m-%d %H:%M")
    time_part = f", {nxt.strftime('%H:%M')}" if nxt.strftime("%H:%M") != "23:59" else ""
    months_short = ["", "янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
    year_part = f" {nxt.year}" if nxt.year != now.year else ""
    next_deadline = f"{nxt.day} {months_short[nxt.month]}{year_part}{time_part}"
    return next_due, next_deadline


async def init_db() -> None:
    """Создаёт таблицы в SQLite и применяет мягкие миграции."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                deadline TEXT,
                due_at TEXT,
                priority TEXT NOT NULL DEFAULT 'medium',
                recurrence TEXT,
                reminded INTEGER NOT NULL DEFAULT 0,
                is_done INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                done_at TEXT
            )
            """
        )
        # Мягкие миграции для уже существующей базы
        cursor = await db.execute("PRAGMA table_info(tasks)")
        columns = {row[1] for row in await cursor.fetchall()}
        if "due_at" not in columns:
            await db.execute("ALTER TABLE tasks ADD COLUMN due_at TEXT")
        if "recurrence" not in columns:
            await db.execute("ALTER TABLE tasks ADD COLUMN recurrence TEXT")
        if "reminded" not in columns:
            await db.execute("ALTER TABLE tasks ADD COLUMN reminded INTEGER NOT NULL DEFAULT 0")

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_messages (
                user_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                PRIMARY KEY (user_id, message_id)
            )
            """
        )
        await db.commit()


async def add_task(
    user_id: int,
    title: str,
    deadline: str | None = None,
    due_at: str | None = None,
    priority: str = "medium",
    recurrence: str | None = None,
) -> int:
    """Добавляет новую задачу и возвращает её внутренний ID."""
    now = datetime.now().isoformat(timespec="seconds")
    rec = recurrence if recurrence in ("daily", "weekly", "monthly") else None
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO tasks (user_id, title, deadline, due_at, priority, recurrence, reminded, is_done, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?)
            """,
            (user_id, title.strip(), deadline, due_at, priority, rec, now),
        )
        await db.commit()
        return int(cursor.lastrowid)


async def update_task(
    user_id: int,
    task_id: int,
    title: str | None = None,
    deadline: str | None = None,
    due_at: str | None = None,
    priority: str | None = None,
    recurrence: str | None = None,
) -> bool:
    """Обновляет существующую активную задачу (перенос даты, изменение текста/приоритета/повтора)."""
    fields: list[str] = []
    values: list[Any] = []

    if title is not None:
        fields.append("title = ?")
        values.append(title.strip())
    if deadline is not None:
        fields.append("deadline = ?")
        values.append(deadline)
    if due_at is not None:
        fields.append("due_at = ?")
        values.append(due_at)
        fields.append("reminded = 0")  # при переносе даты снова включим напоминание
    if priority is not None:
        fields.append("priority = ?")
        values.append(priority)
    if recurrence is not None:
        fields.append("recurrence = ?")
        values.append(recurrence if recurrence in ("daily", "weekly", "monthly") else None)

    if not fields:
        return False

    values.extend([task_id, user_id])
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            f"UPDATE tasks SET {', '.join(fields)} WHERE id = ? AND user_id = ? AND is_done = 0",
            values,
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_tasks(
    user_id: int,
    done: bool = False,
    filter_mode: str = "all",
    limit: int = 25,
) -> list[dict[str, Any]]:
    """
    Возвращает задачи пользователя.
    filter_mode для активных: 'all' (все), 'today' (сегодня + просроченные), 'week' (7 дней + просроченные).
    """
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        where_extra = ""
        params: list[Any] = [user_id, 1 if done else 0]

        if not done and filter_mode == "today":
            end_of_today = datetime.now().strftime("%Y-%m-%d 23:59")
            where_extra = " AND due_at IS NOT NULL AND due_at != '' AND due_at <= ?"
            params.append(end_of_today)
        elif not done and filter_mode == "week":
            end_of_week = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d 23:59")
            where_extra = " AND due_at IS NOT NULL AND due_at != '' AND due_at <= ?"
            params.append(end_of_week)

        if done:
            order_sql = "done_at DESC, id DESC"
        else:
            order_sql = """
                CASE WHEN due_at IS NULL OR due_at = '' THEN 1 ELSE 0 END ASC,
                due_at ASC,
                CASE priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END ASC,
                id ASC
            """

        params.append(limit)
        cursor = await db.execute(
            f"""
            SELECT id, title, deadline, due_at, priority, recurrence, reminded, is_done, created_at, done_at
            FROM tasks
            WHERE user_id = ? AND is_done = ?{where_extra}
            ORDER BY {order_sql}
            LIMIT ?
            """,
            params,
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def mark_task_done(user_id: int, task_id: int) -> tuple[bool, str | None]:
    """
    Отмечает задачу выполненной.
    Если задача повторяющаяся, автоматически создаёт следующую на новый срок.
    Возвращает (успех, следующий_срок_если_повторяющаяся).
    """
    now = datetime.now().isoformat(timespec="seconds")
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM tasks WHERE id = ? AND user_id = ? AND is_done = 0",
            (task_id, user_id),
        )
        task = await cursor.fetchone()
        if not task:
            return False, None

        await db.execute(
            "UPDATE tasks SET is_done = 1, done_at = ? WHERE id = ? AND user_id = ?",
            (now, task_id, user_id),
        )

        next_deadline: str | None = None
        if task["recurrence"] in ("daily", "weekly", "monthly"):
            next_due, next_deadline = compute_next_occurrence(task["due_at"], task["recurrence"])
            await db.execute(
                """
                INSERT INTO tasks (user_id, title, deadline, due_at, priority, recurrence, reminded, is_done, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?)
                """,
                (
                    user_id,
                    task["title"],
                    next_deadline,
                    next_due,
                    task["priority"],
                    task["recurrence"],
                    now,
                ),
            )

        await db.commit()
        return True, next_deadline


async def reopen_task(user_id: int, task_id: int) -> bool:
    """Возвращает выполненную задачу обратно в активные."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            UPDATE tasks
            SET is_done = 0, done_at = NULL, reminded = 0
            WHERE id = ? AND user_id = ? AND is_done = 1
            """,
            (task_id, user_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def delete_task(user_id: int, task_id: int) -> bool:
    """Удаляет задачу пользователя."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM tasks WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_due_reminders(lead_minutes: int = 15) -> list[dict[str, Any]]:
    """
    Возвращает активные задачи с точным временем (не 23:59),
    до которых осталось <= lead_minutes минут и напоминание ещё не отправлялось.
    """
    now = datetime.now()
    soon_str = (now + timedelta(minutes=lead_minutes)).strftime("%Y-%m-%d %H:%M")
    # Не шлём ночные напоминания по давно просроченным (старше 24 часов), только актуальные
    min_str = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT id, user_id, title, deadline, due_at, priority, recurrence
            FROM tasks
            WHERE is_done = 0
              AND reminded = 0
              AND due_at IS NOT NULL
              AND due_at != ''
              AND substr(due_at, 12, 5) != '23:59'
              AND due_at <= ?
              AND due_at >= ?
            ORDER BY due_at ASC
            """,
            (soon_str, min_str),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def mark_reminded(task_id: int) -> None:
    """Отмечает, что напоминание по задаче уже отправлено."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE tasks SET reminded = 1 WHERE id = ?", (task_id,))
        await db.commit()


async def save_message(user_id: int, role: str, content: str) -> None:
    """Сохраняет сообщение в историю диалога (память контекста)."""
    now = datetime.now().isoformat(timespec="seconds")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO messages (user_id, role, content, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (user_id, role, content[:1500], now),
        )
        await db.commit()


async def get_recent_messages(user_id: int, limit: int = 8) -> list[dict[str, str]]:
    """Возвращает последние сообщения пользователя для контекста AI."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT role, content
            FROM messages
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (user_id, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in reversed(rows)]


async def clear_history(user_id: int) -> None:
    """Очищает историю диалога пользователя."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM messages WHERE user_id = ?", (user_id,))
        await db.commit()


async def track_chat_message(user_id: int, message_id: int) -> None:
    """Запоминает ID сообщения в чате, чтобы потом можно было очистить чат."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO chat_messages (user_id, message_id) VALUES (?, ?)",
            (user_id, message_id),
        )
        await db.commit()


async def get_tracked_message_ids(user_id: int) -> list[int]:
    """Возвращает все сохранённые ID сообщений чата для очистки."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT message_id FROM chat_messages WHERE user_id = ? ORDER BY message_id DESC",
            (user_id,),
        )
        rows = await cursor.fetchall()
        return [int(row[0]) for row in rows]


async def clear_tracked_messages(user_id: int) -> None:
    """Очищает список сохранённых ID сообщений после уборки чата."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM chat_messages WHERE user_id = ?", (user_id,))
        await db.commit()
