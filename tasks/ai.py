
import calendar
import json
import re
import urllib.error
import urllib.request
from datetime import date, timedelta

from django.conf import settings


class ParserUnavailable(Exception):

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = {
    name.lower(): index
    for index, name in enumerate(calendar.month_name)
    if name
}
MONTHS.update({name.lower(): index for index, name in enumerate(calendar.month_abbr) if name})

LEADING_PHRASES = [
    "please remind me to",
    "remind me to",
    "remind me",
    "don't forget to",
    "dont forget to",
    "remember to",
    "i need to",
    "i have to",
    "i must",
    "i should",
    "need to",
    "have to",
    "please",
    "todo:",
    "to do:",
]

RECURRENCE_PATTERNS = [
    (r"\bevery\s+day\b|\bdaily\b", "daily"),
    (r"\bevery\s+week\b|\bweekly\b|\bevery\s+(?:" + "|".join(WEEKDAYS) + r")\b", "weekly"),
    (r"\bevery\s+month\b|\bmonthly\b", "monthly"),
    (r"\bevery\s+year\b|\byearly\b|\bannually\b", "yearly"),
]

HIGH_WORDS = r"\b(urgent|urgently|asap|important|critical|immediately|high priority)\b"
LOW_WORDS = r"\b(low priority|whenever|someday|no rush|if possible)\b"


def _next_day_of_month(day, today):

    year, month = today.year, today.month
    for _ in range(24):
        last_day = calendar.monthrange(year, month)[1]
        if day <= last_day:
            candidate = date(year, month, day)
            if candidate >= today:
                return candidate
        month += 1
        if month > 12:
            month, year = 1, year + 1
    raise ValueError(f"cannot find a month with day {day}")


def _next_weekday(name, today, strictly_after=True):
    target = WEEKDAYS.index(name)
    days_ahead = (target - today.weekday()) % 7
    if days_ahead == 0 and strictly_after:
        days_ahead = 7
    return today + timedelta(days=days_ahead)


def _month_day(month, day, today):
    for year in (today.year, today.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= today:
            return candidate
    raise ValueError("invalid day for month")


def _find_due_date(text, today):
    lower = text.lower()
    month_names = "|".join(sorted(MONTHS, key=len, reverse=True))

    # 1. Explicit ISO date: 2026-12-05
    match = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", lower)
    if match:
        year, month, day = (int(part) for part in match.groups())
        return date(year, month, day), [r"\b(?:on\s+|by\s+)?\d{4}-\d{2}-\d{2}\b"]


    if re.search(r"\bday after tomorrow\b", lower):
        return today + timedelta(days=2), [r"\b(?:on\s+|by\s+)?(?:the\s+)?day after tomorrow\b"]
    if re.search(r"\btomorrow\b", lower):
        return today + timedelta(days=1), [r"\b(?:by\s+)?tomorrow\b"]
    if re.search(r"\b(today|tonight)\b", lower):
        return today, [r"\b(?:by\s+)?(?:today|tonight)\b"]
    match = re.search(r"\bin\s+(\d{1,3})\s+(day|days|week|weeks)\b", lower)
    if match:
        amount = int(match.group(1))
        days = amount * 7 if match.group(2).startswith("week") else amount
        return today + timedelta(days=days), [r"\bin\s+\d{1,3}\s+(?:day|days|week|weeks)\b"]
    if re.search(r"\bnext\s+week\b", lower):
        return today + timedelta(days=7), [r"\bnext\s+week\b"]
    if re.search(r"\bnext\s+month\b", lower):
        return _next_day_of_month(1, today.replace(day=1) + timedelta(days=32)), [r"\bnext\s+month\b"]

    # 3. Month + day: "5 March", "5th of March", "March 5", "March 5th"
    match = re.search(
        r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(" + month_names + r")\b", lower
    )
    if match:
        day, month = int(match.group(1)), MONTHS[match.group(2)]
        return _month_day(month, day, today), [
            r"\b(?:on\s+|by\s+)?(?:the\s+)?\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:" + month_names + r")\b"
        ]
    match = re.search(r"\b(" + month_names + r")\s+(\d{1,2})(?:st|nd|rd|th)?\b", lower)
    if match:
        month, day = MONTHS[match.group(1)], int(match.group(2))
        return _month_day(month, day, today), [
            r"\b(?:on\s+|by\s+)?(?:" + month_names + r")\s+\d{1,2}(?:st|nd|rd|th)?\b"
        ]

    # 4. Weekday: "on friday", "next monday", "every monday"
    match = re.search(r"\b(?:on\s+|by\s+|next\s+|this\s+|every\s+)?(" + "|".join(WEEKDAYS) + r")\b", lower)
    if match:
        return _next_weekday(match.group(1), today), [
            r"\b(?:on\s+|by\s+|next\s+|this\s+|every\s+)?(?:" + "|".join(WEEKDAYS) + r")\b"
        ]

    # 5. Ordinal day of month: "on the 1st", "the 15th of every month"
    match = re.search(r"\b(\d{1,2})(st|nd|rd|th)\b", lower)
    if match:
        day = int(match.group(1))
        if 1 <= day <= 31:
            return _next_day_of_month(day, today), [
                r"\b(?:on\s+|by\s+)?(?:the\s+)?\d{1,2}(?:st|nd|rd|th)\b(?:\s+of)?"
            ]

    return None, []


def _clean_title(text, strip_patterns):
    title = text.strip()

    for pattern in strip_patterns:
        title = re.sub(pattern, " ", title, flags=re.IGNORECASE)
    for pattern, _ in RECURRENCE_PATTERNS:
        title = re.sub(pattern, " ", title, flags=re.IGNORECASE)
    title = re.sub(HIGH_WORDS, " ", title, flags=re.IGNORECASE)
    title = re.sub(LOW_WORDS, " ", title, flags=re.IGNORECASE)

    title = " ".join(title.split())  # collapse whitespace
    lowered = title.lower()
    for phrase in LEADING_PHRASES:
        if lowered.startswith(phrase + " ") or lowered == phrase:
            title = title[len(phrase):].strip()
            lowered = title.lower()

    # Drop dangling words left behind, e.g. "pay rent of" / "call mom on"
    title = re.sub(r"(?:\s+\b(?:on|by|of|at|the|every|in|for)\b)+$", "", title, flags=re.IGNORECASE)
    title = title.strip(" ,.;:!-")
    if title:
        title = title[0].upper() + title[1:]
    return title[:200]


def parse_task_text(text, today):
    """Rule-based natural-language parser.

    >>> parse_task_text("Remind me to pay rent on the 1st of every month", date(2026, 11, 29))
    {'title': 'Pay rent', 'description': 'Remind me to pay rent on the 1st of every month',
     'due_date': '2026-12-01', 'priority': 'medium', 'recurrence': 'monthly'}
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text must be a non-empty string")
    text = text.strip()
    lower = text.lower()

    recurrence = None
    for pattern, value in RECURRENCE_PATTERNS:
        if re.search(pattern, lower):
            recurrence = value
            break

    due_date, strip_patterns = _find_due_date(text, today)
    if due_date is None and recurrence == "daily":
        due_date = today
    elif due_date is None and recurrence:
        # "every week" / "every month" with no anchor -> first occurrence from today
        step = {"weekly": 7, "monthly": 30, "yearly": 365}[recurrence]
        due_date = today + timedelta(days=step) if step else today

    if re.search(HIGH_WORDS, lower):
        priority = "high"
    elif re.search(LOW_WORDS, lower):
        priority = "low"
    else:
        priority = "medium"

    return {
        "title": _clean_title(text, strip_patterns),
        "description": text,
        "due_date": due_date.isoformat() if due_date else None,
        "priority": priority,
        "recurrence": recurrence,
    }




LLM_PROMPT = (
    "You turn a to-do sentence into JSON. Today is {today}. Reply with ONLY a JSON "
    'object with keys: "title" (short, imperative), "description" (the original '
    'sentence), "due_date" ("YYYY-MM-DD" or null), "priority" ("low", "medium" or '
    '"high"), "recurrence" ("daily", "weekly", "monthly", "yearly" or null).'
)


def parse_task_text_llm(text, today):
    """Call an OpenAI-compatible chat API. Same input/output as parse_task_text."""
    payload = {
        "model": settings.LLM_MODEL,
        "messages": [
            {"role": "system", "content": LLM_PROMPT.format(today=today.isoformat())},
            {"role": "user", "content": text},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0,
    }
    request = urllib.request.Request(
        settings.LLM_API_URL,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.LLM_API_KEY}",
        },
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        body = json.loads(response.read())
    content = body["choices"][0]["message"]["content"]
    return json.loads(content)  # may be anything -> the serializer validates it


def get_text_parser():
    """Return the configured parse function. This is the swap point."""
    if settings.TASK_PARSER == "llm":
        if not settings.LLM_API_KEY:
            raise ParserUnavailable("LLM_API_KEY is not set")
        return parse_task_text_llm
    return parse_task_text




def _split_steps(text):
    parts = re.split(r",|;|\band then\b|\bthen\b|\band\b", text, flags=re.IGNORECASE)
    return [" ".join(part.split()).strip(" .") for part in parts if part and part.strip(" .")]


def break_down_task(task):
    """Split a task into subtasks.

    "Buy milk, eggs and bread"  ->  ["Buy milk", "Eggs", "Bread"]
    If the title can't be split, try the description, then fall back to a
    plan / do / review template.
    """
    steps = _split_steps(task.title)
    if len(steps) < 2:
        steps = _split_steps(task.description or "")
    if len(steps) < 2:
        steps = [f"Plan: {task.title}", f"Do: {task.title}", f"Review: {task.title}"]

    subtasks = []
    for step in steps:
        step = step[0].upper() + step[1:]
        subtasks.append(
            {
                "title": step[:200],
                "description": f"Subtask of: {task.title}",
                "priority": task.priority,
                "due_date": task.due_date.isoformat() if task.due_date else None,
            }
        )
    return subtasks
