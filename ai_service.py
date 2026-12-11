import calendar
from datetime import datetime, timedelta
from typing import Any, Literal

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from config import GEMINI_API_KEY, GEMINI_MODEL, now_local

client = genai.Client(api_key=GEMINI_API_KEY)

WEEKDAYS_RU = [
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
    "Воскресенье",
]

MONTHS_RU = [
    "",
    "Январь",
    "Февраль",
    "Март",
    "Апрель",
    "Май",
    "Июнь",
    "Июль",
    "Август",
    "Сентябрь",
    "Октябрь",
    "Ноябрь",
    "Декабрь",
]


def _add_months(dt: datetime, months: int) -> datetime:
    """Аккуратно прибавляет N месяцев к дате (учитывая разную длину месяцев и переход года)."""
    total_months = (dt.month - 1) + months
    year = dt.year + total_months // 12
    month = total_months % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


class ExtractedTask(BaseModel):
    title: str = Field(description="Короткая, чёткая формулировка задачи в инфинитиве (до 120 символов)")
    deadline: str | None = Field(
        default=None,
        description="Срок выполнения в понятном виде на русском. Если дата в текущем году — например: 'Сегодня, 18:00', 'Воскресенье, 13 дек', '17 дек'. Если дата в следующем году — обязательно укажи год, например: '20 янв 2027'. Если срок не указан — null.",
    )
    due_at: str | None = Field(
        default=None,
        description="Точная будущая дата и время для сортировки и напоминаний в формате 'YYYY-MM-DD HH:MM'. Если указана только дата без времени — ставь '23:59'. Если срок вообще не указан — null.",
    )
    priority: Literal["high", "medium", "low"] = Field(
        default="medium",
        description="Приоритет задачи: high — срочно/важно, medium — обычная, low — можно позже",
    )
    recurrence: Literal["none", "daily", "weekly", "monthly"] = Field(
        default="none",
        description="Повторение: 'daily' (каждый день), 'weekly' (каждую неделю / каждую пятницу), 'monthly' (каждый месяц / каждого 1 числа), иначе 'none'.",
    )


class TaskOperation(BaseModel):
    op: Literal["update", "done", "delete"] = Field(
        description="Действие над существующей задачей: 'update' (перенести дату/изменить название/приоритет/повтор), 'done' (отметить выполненной), 'delete' (удалить)."
    )
    task_number: int = Field(
        description="Порядковый номер существующей задачи из списка активных задач (1, 2, 3...)."
    )
    new_title: str | None = Field(default=None, description="Новое название задачи (только если пользователь просит переименовать)")
    new_deadline: str | None = Field(default=None, description="Новый срок в понятном виде на русском (при переносе даты)")
    new_due_at: str | None = Field(default=None, description="Новая точная дата в формате 'YYYY-MM-DD HH:MM' (при переносе даты)")
    new_priority: Literal["high", "medium", "low"] | None = Field(default=None, description="Новый приоритет (если просили поменять)")
    new_recurrence: Literal["none", "daily", "weekly", "monthly"] | None = Field(default=None, description="Новое правило повторения (если просили поменять)")


class AssistantResult(BaseModel):
    intent: Literal["tasks", "manage", "chat"] = Field(
        description=(
            "tasks — добавить новые задачи; "
            "manage — изменить, перенести, закрыть (выполнить) или удалить УЖЕ СУЩЕСТВУЮЩУЮ задачу из списка; "
            "chat — обычный вопрос, просьба совета или разговор."
        )
    )
    transcript: str | None = Field(
        default=None,
        description="Точная расшифровка голосового сообщения на русском (только если на вход пришло аудио, иначе null)",
    )
    tasks: list[ExtractedTask] = Field(
        default_factory=list,
        description="Список новых задач (заполняется при intent='tasks')",
    )
    operations: list[TaskOperation] = Field(
        default_factory=list,
        description="Список действий над существующими задачами (заполняется при intent='manage')",
    )
    reply: str = Field(
        description="Короткий, дружелюбный и полезный ответ пользователю на русском языке (без лишней воды)"
    )


SYSTEM_PROMPT = """Ты — умный личный AI-ассистент по задачам в Telegram.
Ты умеешь:
1) Создавать новые задачи (intent="tasks"), в том числе повторяющиеся ("каждый день", "каждую пятницу", "каждый месяц").
2) Управлять УЖЕ СУЩЕСТВУЮЩИМИ задачами из списка пользователя (intent="manage"):
   - переносить дату/время ("перенеси созвон на пятницу в 14:00", "сдвинь вторую задачу на завтра") -> op="update"
   - закрывать выполненные ("я уже сдал макет", "закрой первую задачу", "кофе купил") -> op="done"
   - удалять ненужные ("удали задачу про кофе", "убери третью задачу") -> op="delete"
   ВАЖНО: для intent="manage" всегда находи точный порядковый номер task_number из блока "Текущие активные задачи пользователя". Если подходящей задачи в списке нет — ставь intent="chat" и вежливо уточни.
3) Отвечать на вопросы и давать советы по планированию (intent="chat").

Строгие правила вычисления даты due_at / new_due_at ('YYYY-MM-DD HH:MM'):
- Всегда опирайся на переданный ниже актуальный календарь (текущий год, месяц, день и день недели).
- Все задачи планируются на НАСТОЯЩЕЕ ИЛИ БУДУЩЕЕ (никогда в прошлое):
  * Если названа календарная дата без года (например, "17 декабря" или "20 января"):
    - если эта дата в текущем году ещё не прошла (сегодня или позже) — ставь ТЕКУЩИЙ год;
    - если в текущем году уже прошла (например, сейчас декабрь 2026, а сказали "20 января") — ставь СЛЕДУЮЩИЙ год (2027-01-20) и в deadline обязательно укажи год ("20 янв 2027").
  * "сегодня" -> сегодняшняя дата; "завтра" -> завтрашняя дата; "послезавтра" -> +2 дня.
  * "через день/2 дня/неделю/месяц/полгода" -> бери из блока опорных дат.
  * День недели ("в воскресенье", "в среду", "в четверг") -> ВСЕГДА бери БЛИЖАЙШИЙ впереди такой день недели из таблицы "Ближайшие дни недели" (если не сказано явно "в следующее воскресенье" или "через неделю в среду").
  * Если указано время ("в 10", "в 15:30") — подставь его; если время не указано — ставь "23:59".
  * Для повторяющейся задачи (например, "каждый день пить витамины в 9:00" или "каждую пятницу в 18:00 отчёт") обязательно поставь ближайшее наступление в due_at и укажи recurrence ("daily" / "weekly" / "monthly").
  * Если в фразе нет никакого намёка на срок и повторение — ставь due_at=null, deadline=null, recurrence="none".

Прочие правила:
- Приоритет: срочные встречи, дедлайны сегодня/завтра, слова "срочно/важно" — "high"; обычные дела — "medium"; далёкие или необязательные идеи — "low".
- Если на вход пришло аудио — обязательно заполни поле transcript его точной расшифровкой.
- Отвечай всегда на русском языке, кратко и по делу.
"""


def _build_calendar_hint() -> str:
    """Строит точный календарный справочник: текущая дата, ближайшие дни недели и опорные интервалы."""
    now = now_local()
    lines = [
        f"АКТУАЛЬНАЯ ДАТА И ВРЕМЯ: {now.strftime('%Y-%m-%d %H:%M')} "
        f"({WEEKDAYS_RU[now.weekday()]}, {MONTHS_RU[now.month]} {now.year} года)",
        "",
        "Опорные даты (вычислены точно):",
        f"- Сегодня: {now.strftime('%Y-%m-%d')} ({WEEKDAYS_RU[now.weekday()]})",
        f"- Завтра (+1 день): {(now + timedelta(days=1)).strftime('%Y-%m-%d')} ({WEEKDAYS_RU[(now + timedelta(days=1)).weekday()]})",
        f"- Послезавтра / через 2 дня (+2 дня): {(now + timedelta(days=2)).strftime('%Y-%m-%d')} ({WEEKDAYS_RU[(now + timedelta(days=2)).weekday()]})",
        f"- Через 3 дня (+3 дня): {(now + timedelta(days=3)).strftime('%Y-%m-%d')} ({WEEKDAYS_RU[(now + timedelta(days=3)).weekday()]})",
        f"- Через неделю (+7 дней): {(now + timedelta(days=7)).strftime('%Y-%m-%d')} ({WEEKDAYS_RU[(now + timedelta(days=7)).weekday()]})",
        f"- Через 2 недели (+14 дней): {(now + timedelta(days=14)).strftime('%Y-%m-%d')} ({WEEKDAYS_RU[(now + timedelta(days=14)).weekday()]})",
        f"- Через месяц (+1 мес): {_add_months(now, 1).strftime('%Y-%m-%d')}",
        f"- Через 3 месяца (+3 мес): {_add_months(now, 3).strftime('%Y-%m-%d')}",
        f"- Через полгода (+6 мес): {_add_months(now, 6).strftime('%Y-%m-%d')}",
        f"- Через год (+12 мес): {_add_months(now, 12).strftime('%Y-%m-%d')}",
        "",
        "Ближайшие дни недели впереди:",
    ]
    for offset in range(1, 8):
        day = now + timedelta(days=offset)
        lines.append(f"- Ближайший(ая/ее) {WEEKDAYS_RU[day.weekday()]}: {day.strftime('%Y-%m-%d')}")

    return "\n".join(lines)


def _fix_single_date(due_at: str | None, deadline: str | None) -> tuple[str | None, str | None]:
    """Страховка на Python: если дата оказалась в прошлом — переносит на следующий год."""
    if not due_at:
        return due_at, deadline

    today = now_local().date()
    raw = due_at.strip()
    try:
        parsed = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        try:
            parsed = datetime.strptime(raw[:10], "%Y-%m-%d").replace(hour=23, minute=59)
        except ValueError:
            return due_at, deadline

    if parsed.date() < today:
        next_year = parsed.year + 1
        max_day = calendar.monthrange(next_year, parsed.month)[1]
        parsed = parsed.replace(year=next_year, day=min(parsed.day, max_day))
        if deadline and str(next_year) not in deadline:
            deadline = f"{deadline} {next_year}"

    return parsed.strftime("%Y-%m-%d %H:%M"), deadline


def _normalize_result_dates(result: AssistantResult) -> AssistantResult:
    for task in result.tasks:
        task.due_at, task.deadline = _fix_single_date(task.due_at, task.deadline)
    for op in result.operations:
        op.new_due_at, op.new_deadline = _fix_single_date(op.new_due_at, op.new_deadline)
    return result


def _build_context_block(
    active_tasks: list[dict[str, Any]],
    history: list[dict[str, str]],
) -> str:
    lines = [_build_calendar_hint()]

    if active_tasks:
        lines.append("\nТекущие активные задачи пользователя (номера 1, 2, 3... используются для manage):")
        for idx, t in enumerate(active_tasks[:20], start=1):
            dl = f" | срок: {t['deadline']}" if t.get("deadline") else ""
            rec = f" | повтор: {t['recurrence']}" if t.get("recurrence") else ""
            lines.append(f"{idx}. [{t['priority']}] {t['title']}{dl}{rec}")
    else:
        lines.append("\nУ пользователя пока нет активных задач.")

    if history:
        lines.append("\nПоследние сообщения диалога:")
        for msg in history[-6:]:
            who = "Пользователь" if msg["role"] == "user" else "Ассистент"
            lines.append(f"{who}: {msg['content']}")

    return "\n".join(lines)


async def analyze_text(
    text: str,
    active_tasks: list[dict[str, Any]],
    history: list[dict[str, str]],
) -> AssistantResult:
    """Анализирует текстовое сообщение: добавляет/управляет задачами или отвечает как ассистент."""
    context_block = _build_context_block(active_tasks, history)
    prompt = f"{context_block}\n\nНовое сообщение пользователя:\n{text}"

    response = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=AssistantResult,
            temperature=0.1,
        ),
    )
    result = AssistantResult.model_validate_json(response.text)
    return _normalize_result_dates(result)


async def analyze_voice(
    audio_bytes: bytes,
    active_tasks: list[dict[str, Any]],
    history: list[dict[str, str]],
    mime_type: str = "audio/ogg",
) -> AssistantResult:
    """Расшифровывает голосовое сообщение из Telegram и добавляет/управляет задачами."""
    context_block = _build_context_block(active_tasks, history)
    instruction = (
        f"{context_block}\n\n"
        "Пользователь прислал голосовое сообщение. "
        "Расшифруй его в поле transcript и выполни запрос: добавь задачи (tasks), "
        "управляй существующими (manage: перенеси/закрой/удали) или ответь на вопрос (chat)."
    )

    response = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=[
            types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
            instruction,
        ],
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=AssistantResult,
            temperature=0.1,
        ),
    )
    result = AssistantResult.model_validate_json(response.text)
    return _normalize_result_dates(result)


async def build_daily_summary(active_tasks: list[dict[str, Any]]) -> str:
    """Генерирует короткую AI-сводку дня и план, с чего лучше начать."""
    if not active_tasks:
        return "У тебя сейчас нет активных задач — можно отдохнуть или надиктовать планы на день!"

    task_lines = []
    for idx, t in enumerate(active_tasks, start=1):
        dl = f" (срок: {t['deadline']})" if t.get("deadline") else ""
        task_lines.append(f"{idx}. [{t['priority']}] {t['title']}{dl}")

    prompt = (
        f"{_build_calendar_hint()}\n\n"
        "Вот активные задачи пользователя (уже отсортированы по календарю):\n"
        + "\n".join(task_lines)
        + "\n\nСделай короткую, бодрую сводку дня на русском (до 8 строк): "
        "1) назови 1–2 главные задачи, с которых лучше начать прямо сейчас (включая просроченные, если есть); "
        "2) подскажи, что запланировано дальше по календарю; "
        "3) дай короткий совет по фокусу. Используй простой текст без Markdown-звёздочек."
    )

    response = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(temperature=0.5),
    )
    return (response.text or "Не удалось сформировать сводку.").strip()
