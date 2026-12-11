import calendar
import logging
from datetime import datetime, timedelta
from typing import Any

import aiosqlite

from config import DATABASE_URL, DB_PATH, now_local

logger = logging.getLogger("task_bot.db")

RECURRENCE_LABELS = {
    "daily": "каждый день",
    "weekly": "каждую неделю",
    "monthly": "каждый месяц",
}

_pg_pool: Any = None


def _is_pg() -> bool:
    return bool(DATABASE_URL)


def _normalize_pg_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://") :]
    return url


def _add_months(dt: datetime, months: int) -> datetime:
    total_months = (dt.month - 1) + months
    year = dt.year + total_months // 12
    month = total_months % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def compute_next_occurrence(due_at: str | None, recurrence: str) -> tuple[str, str]:
    """Вычисляет следующую дату (due_at, deadline) для повторяющейся задачи."""
    now = now_local()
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
    """Инициализирует PostgreSQL (если задан DATABASE_URL) или локальную SQLite."""
    global _pg_pool

    if _is_pg():
        import asyncpg

        _pg_pool = await asyncpg.create_pool(
            dsn=_normalize_pg_url(DATABASE_URL),
            min_size=1,
            max_size=5,
        )
        async with _pg_pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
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
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_messages (
                    user_id BIGINT NOT NULL,
                    message_id BIGINT NOT NULL,
                    PRIMARY KEY (user_id, message_id)
                )
                """
            )
        logger.info("Подключена облачная база данных PostgreSQL.")
        return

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
    logger.info("Подключена локальная база данных SQLite: %s", DB_PATH)


async def close_db() -> None:
    """Аккуратно закрывает пул PostgreSQL при остановке бота."""
    global _pg_pool
    if _pg_pool is not None:
        await _pg_pool.close()
        _pg_pool = None


async def add_task(
    user_id: int,
    title: str,
    deadline: str | None = None,
    due_at: str | None = None,
    priority: str = "medium",
    recurrence: str | None = None,
) -> int:
    """Добавляет новую задачу и возвращает её внутренний ID."""
    now = now_local().isoformat(timespec="seconds")
    rec = recurrence if recurrence in ("daily", "weekly", "monthly") else None

    if _is_pg():
        async with _pg_pool.acquire() as conn:
            row_id = await conn.fetchval(
                """
                INSERT INTO tasks (user_id, title, deadline, due_at, priority, recurrence, reminded, is_done, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, 0, 0, $7)
                RETURNING id
                """,
                user_id,
                title.strip(),
                deadline,
                due_at,
                priority,
                rec,
                now,
            )
            return int(row_id)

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
    updates: list[tuple[str, Any]] = []
    if title is not None:
        updates.append(("title", title.strip()))
    if deadline is not None:
        updates.append(("deadline", deadline))
    if due_at is not None:
        updates.append(("due_at", due_at))
        updates.append(("reminded", 0))
    if priority is not None:
        updates.append(("priority", priority))
    if recurrence is not None:
        updates.append(("recurrence", recurrence if recurrence in ("daily", "weekly", "monthly") else None))

    if not updates:
        return False

    if _is_pg():
        set_parts = [f"{col} = ${idx}" for idx, (col, _) in enumerate(updates, start=1)]
        vals = [val for _, val in updates]
        id_idx = len(vals) + 1
        uid_idx = len(vals) + 2
        vals.extend([task_id, user_id])
        async with _pg_pool.acquire() as conn:
            status = await conn.execute(
                f"UPDATE tasks SET {', '.join(set_parts)} WHERE id = ${id_idx} AND user_id = ${uid_idx} AND is_done = 0",
                *vals,
            )
            return not status.endswith(" 0")

    set_parts = [f"{col} = ?" for col, _ in updates]
    vals = [val for _, val in updates]
    vals.extend([task_id, user_id])
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            f"UPDATE tasks SET {', '.join(set_parts)} WHERE id = ? AND user_id = ? AND is_done = 0",
            vals,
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
    if done:
        order_sql = "done_at DESC, id DESC"
    else:
        order_sql = """
            CASE WHEN due_at IS NULL OR due_at = '' THEN 1 ELSE 0 END ASC,
            due_at ASC,
            CASE priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END ASC,
            id ASC
        """

    cutoff: str | None = None
    if not done and filter_mode == "today":
        cutoff = now_local().strftime("%Y-%m-%d 23:59")
    elif not done and filter_mode == "week":
        cutoff = (now_local() + timedelta(days=7)).strftime("%Y-%m-%d 23:59")

    if _is_pg():
        params: list[Any] = [user_id, 1 if done else 0]
        where_extra = ""
        if cutoff is not None:
            params.append(cutoff)
            where_extra = f" AND due_at IS NOT NULL AND due_at != '' AND due_at <= ${len(params)}"
        params.append(limit)
        limit_idx = len(params)
        async with _pg_pool.acquire() as conn:
            rows = await conn.fetch(
                f"""
                SELECT id, title, deadline, due_at, priority, recurrence, reminded, is_done, created_at, done_at
                FROM tasks
                WHERE user_id = $1 AND is_done = $2{where_extra}
                ORDER BY {order_sql}
                LIMIT ${limit_idx}
                """,
                *params,
            )
            return [dict(row) for row in rows]

    params = [user_id, 1 if done else 0]
    where_extra = ""
    if cutoff is not None:
        where_extra = " AND due_at IS NOT NULL AND due_at != '' AND due_at <= ?"
        params.append(cutoff)
    params.append(limit)
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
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
    """
    now = now_local().isoformat(timespec="seconds")

    if _is_pg():
        async with _pg_pool.acquire() as conn:
            async with conn.transaction():
                task = await conn.fetchrow(
                    "SELECT * FROM tasks WHERE id = $1 AND user_id = $2 AND is_done = 0",
                    task_id,
                    user_id,
                )
                if not task:
                    return False, None

                await conn.execute(
                    "UPDATE tasks SET is_done = 1, done_at = $1 WHERE id = $2 AND user_id = $3",
                    now,
                    task_id,
                    user_id,
                )

                next_deadline: str | None = None
                if task["recurrence"] in ("daily", "weekly", "monthly"):
                    next_due, next_deadline = compute_next_occurrence(task["due_at"], task["recurrence"])
                    await conn.execute(
                        """
                        INSERT INTO tasks (user_id, title, deadline, due_at, priority, recurrence, reminded, is_done, created_at)
                        VALUES ($1, $2, $3, $4, $5, $6, 0, 0, $7)
                        """,
                        user_id,
                        task["title"],
                        next_deadline,
                        next_due,
                        task["priority"],
                        task["recurrence"],
                        now,
                    )
                return True, next_deadline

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

        next_deadline = None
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
    if _is_pg():
        async with _pg_pool.acquire() as conn:
            status = await conn.execute(
                """
                UPDATE tasks
                SET is_done = 0, done_at = NULL, reminded = 0
                WHERE id = $1 AND user_id = $2 AND is_done = 1
                """,
                task_id,
                user_id,
            )
            return not status.endswith(" 0")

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
    if _is_pg():
        async with _pg_pool.acquire() as conn:
            status = await conn.execute(
                "DELETE FROM tasks WHERE id = $1 AND user_id = $2",
                task_id,
                user_id,
            )
            return not status.endswith(" 0")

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
    now = now_local()
    soon_str = (now + timedelta(minutes=lead_minutes)).strftime("%Y-%m-%d %H:%M")
    min_str = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")

    if _is_pg():
        async with _pg_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, user_id, title, deadline, due_at, priority, recurrence
                FROM tasks
                WHERE is_done = 0
                  AND reminded = 0
                  AND due_at IS NOT NULL
                  AND due_at != ''
                  AND substring(due_at from 12 for 5) != '23:59'
                  AND due_at <= $1
                  AND due_at >= $2
                ORDER BY due_at ASC
                """,
                soon_str,
                min_str,
            )
            return [dict(row) for row in rows]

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
    if _is_pg():
        async with _pg_pool.acquire() as conn:
            await conn.execute("UPDATE tasks SET reminded = 1 WHERE id = $1", task_id)
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE tasks SET reminded = 1 WHERE id = ?", (task_id,))
        await db.commit()


async def save_message(user_id: int, role: str, content: str) -> None:
    """Сохраняет сообщение в историю диалога (память контекста)."""
    now = now_local().isoformat(timespec="seconds")

    if _is_pg():
        async with _pg_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO messages (user_id, role, content, created_at)
                VALUES ($1, $2, $3, $4)
                """,
                user_id,
                role,
                content[:1500],
                now,
            )
        return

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
    if _is_pg():
        async with _pg_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT role, content
                FROM messages
                WHERE user_id = $1
                ORDER BY id DESC
                LIMIT $2
                """,
                user_id,
                limit,
            )
            return [dict(row) for row in reversed(rows)]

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
    if _is_pg():
        async with _pg_pool.acquire() as conn:
            await conn.execute("DELETE FROM messages WHERE user_id = $1", user_id)
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM messages WHERE user_id = ?", (user_id,))
        await db.commit()


async def track_chat_message(user_id: int, message_id: int) -> None:
    """Запоминает ID сообщения в чате, чтобы потом можно было очистить чат."""
    if _is_pg():
        async with _pg_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO chat_messages (user_id, message_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                user_id,
                message_id,
            )
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO chat_messages (user_id, message_id) VALUES (?, ?)",
            (user_id, message_id),
        )
        await db.commit()


async def get_tracked_message_ids(user_id: int) -> list[int]:
    """Возвращает все сохранённые ID сообщений чата для очистки."""
    if _is_pg():
        async with _pg_pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT message_id FROM chat_messages WHERE user_id = $1 ORDER BY message_id DESC",
                user_id,
            )
            return [int(row["message_id"]) for row in rows]

    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT message_id FROM chat_messages WHERE user_id = ? ORDER BY message_id DESC",
            (user_id,),
        )
        rows = await cursor.fetchall()
        return [int(row[0]) for row in rows]


async def clear_tracked_messages(user_id: int) -> None:
    """Очищает список сохранённых ID сообщений после уборки чата."""
    if _is_pg():
        async with _pg_pool.acquire() as conn:
            await conn.execute("DELETE FROM chat_messages WHERE user_id = $1", user_id)
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM chat_messages WHERE user_id = ?", (user_id,))
        await db.commit()
