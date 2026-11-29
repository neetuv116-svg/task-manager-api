# Task Manager API

A REST API built with **Django + Django REST Framework + PostgreSQL** where you can
create tasks normally or by typing plain English, for example
*"Remind me to pay rent on the 1st of every month"*. The API also supports:

- Subtasks (one level deep) and automatic task breakdown
- Validation with **one consistent error shape** for every error
- **Idempotent** creation with an `Idempotency-Key` header (safe retries)
- Filtering, search, ordering and pagination (10 per page)
- A swappable natural-language parser: rule-based now, an LLM later
- Documentation: this README, a hand-written `openapi.yaml` and a Postman collection

---

## Project structure

```
config/               Django project (settings, urls)
tasks/
  models.py           Task model (self-referencing parent FK, CASCADE)
  serializers.py      TaskSerializer + validation rules
  views.py            TaskViewSet (CRUD overrides + custom @action endpoints)
  ai.py               parse_task_text(), break_down_task(), optional LLM parser
  errors.py           error_response(), serializer_errors_to_details(), exception handler
  idempotency.py      In-memory Idempotency-Key store (decorator)
  tests.py            Automated tests (python manage.py test)
openapi.yaml          OpenAPI 3 spec, written by hand
postman_collection.json  All requests, including error cases
docker-compose.yml    Postgres 16
```

---

## Setup

**Requirements:** Python 3.10+, Docker Desktop, Git.

> Note: Docker Desktop could not run on my laptop, so I ran PostgreSQL 19 locally (installed with pgAdmin).
> The `docker-compose.yml` is included for running Postgres in Docker.



```bash
# 1. Clone and enter the project
git clone <your-repo-url> task-manager-api
cd task-manager-api

# 2. Create and activate a virtual environment
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

# 3. Install requirements
pip install -r requirements.txt

# 4. Create your .env from the example (edit values if you like)
cp .env.example .env            # Windows: copy .env.example .env

# 5. Start Postgres in Docker
docker compose up -d

# 6. Create the tables
python manage.py makemigrations tasks
python manage.py migrate

# 7. Run the server
python manage.py runserver
```

The API is now at `http://localhost:8000/api/tasks/`.

**Connect a DB client** (pgAdmin, DBeaver, TablePlus) with host `localhost`,
port `5432`, database `taskmanager`, user `postgres`, password `postgres`.
The table is `tasks_task`.

**Run the automated tests:** `python manage.py test`

### Using a real LLM (optional)

By default the rule-based parser is used and **no API key is needed**.
To use an OpenAI-compatible model instead, add to `.env`:

```
TASK_PARSER=llm
LLM_API_KEY=your-key-here
```

`settings.py` reads the key with `os.environ.get("LLM_API_KEY")`. If
`TASK_PARSER=llm` and the key is missing, `/api/tasks/from-text/` returns
**503** in the error shape instead of crashing. `.env` is in `.gitignore`;
never commit a key.

---

## The Task model

| Field | Type | Notes |
|---|---|---|
| id | integer | auto |
| title | string | required, not empty, max 200 |
| description | string | required, not empty |
| completed | boolean | default `false`, must be a real JSON boolean |
| due_date | date | optional, `YYYY-MM-DD`, must be a real date |
| priority | string | `low` / `medium` / `high`, default `medium` |
| recurrence | string | optional: `daily` / `weekly` / `monthly` / `yearly` (filled by the text parser) |
| parent | integer | read-only; set by the subtask endpoints. `on_delete=CASCADE`, `related_name="subtasks"` |
| subtask_count | integer | read-only |
| created_at / updated_at | datetime | automatic |

---

## Error shape

Every error (400, 404, 422, 502, 503) looks exactly like this. `code` and
`message` are always strings and `details` is always a list.

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Validation failed",
    "details": [{ "field": "title", "issue": "must not be empty" }]
  }
}
```

| Status | code | When |
|---|---|---|
| 400 | `VALIDATION_ERROR` | Invalid body, filter value or text |
| 400 | `INVALID_JSON` | Body is not valid JSON |
| 400 | `SUBTASK_NESTING_NOT_ALLOWED` | Adding subtasks to / breaking down a subtask |
| 400 | `INVALID_PRIORITY` | `/priority/{level}/` with an unknown level |
| 404 | `NOT_FOUND` | Unknown task id or page out of range |
| 405 | `METHOD_NOT_ALLOWED` | Wrong HTTP method |
| 422 | `IDEMPOTENCY_KEY_REUSED` | Same key, different body |
| 502 | `PARSER_FAILED` / `PARSER_OUTPUT_INVALID` | Parser crashed or returned an invalid task |
| 502 | `BREAKDOWN_FAILED` / `BREAKDOWN_OUTPUT_INVALID` | Breakdown crashed or returned an invalid subtask |
| 503 | `LLM_UNAVAILABLE` | LLM mode on but `LLM_API_KEY` missing |

How it's built: `error_response(code, message, details, status)` builds the
Response; `serializer_errors_to_details()` turns `serializer.errors` into the
`details` list; the viewset overrides `create`, `update`, `retrieve` and
`destroy` to call `serializer.is_valid()` itself and catch missing objects. A
custom DRF exception handler (`tasks.errors.api_exception_handler`) puts
everything else (bad JSON, bad page, bad filter, wrong method) into the same shape.

---

## Endpoints

Base URL: `http://localhost:8000`

| Method | URL | Purpose |
|---|---|---|
| GET | `/api/tasks/` | List tasks (filters, search, ordering, pagination) |
| POST | `/api/tasks/` | Create a task (201), supports `Idempotency-Key` |
| GET | `/api/tasks/{id}/` | Retrieve one task |
| PUT / PATCH | `/api/tasks/{id}/` | Update a task |
| DELETE | `/api/tasks/{id}/` | Delete a task and its subtasks (204) |
| POST | `/api/tasks/from-text/` | Create a task from plain English, supports `Idempotency-Key` |
| GET | `/api/tasks/{id}/subtasks/` | List a task's subtasks |
| POST | `/api/tasks/{id}/subtasks/` | Create one subtask (201) |
| POST | `/api/tasks/{id}/breakdown/` | Auto-split a task into subtasks (201), supports `Idempotency-Key` |
| GET | `/api/tasks/priority/{level}/` | Tasks with priority `low`, `medium` or `high` |

### Create a task

`POST /api/tasks/`

```json
{
  "title": "Pay rent",
  "description": "Transfer rent to landlord",
  "due_date": "2026-12-01",
  "priority": "high"
}
```

Response `201 Created`

```json
{
  "id": 1,
  "title": "Pay rent",
  "description": "Transfer rent to landlord",
  "completed": false,
  "due_date": "2026-12-01",
  "priority": "high",
  "recurrence": null,
  "parent": null,
  "subtask_count": 0,
  "created_at": "2026-11-29T18:00:00.123456+05:30",
  "updated_at": "2026-11-29T18:00:00.123456+05:30"
}
```

### Validation error example

`POST /api/tasks/`

```json
{ "title": "", "description": "Rent", "due_date": "2026-02-30", "priority": "urgent" }
```

Response `400 Bad Request`

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Validation failed",
    "details": [
      { "field": "title", "issue": "must not be empty" },
      { "field": "due_date", "issue": "must be a real date in YYYY-MM-DD format" },
      { "field": "priority", "issue": "must be one of low, medium, high" }
    ]
  }
}
```

### List tasks

`GET /api/tasks/?priority=high&completed=false&search=rent&ordering=-created_at&page=1`

Response `200 OK`

```json
{
  "count": 1,
  "next": null,
  "previous": null,
  "results": [ { "id": 1, "title": "Pay rent", "...": "..." } ]
}
```

| Feature | Example |
|---|---|
| Pagination (10 per page) | `?page=2` |
| Filter by completion | `?completed=true` |
| Filter by priority | `?priority=high` |
| Only subtasks of a task | `?parent=3` |
| Search title + description | `?search=rent` |
| Ordering | `?ordering=-created_at` (also `due_date`, `title`, `updated_at`, `id`) |

All of these can be combined in one request.

### Retrieve / update / delete

- `GET /api/tasks/1/` returns `200` with the task
- `PATCH /api/tasks/1/` with `{"completed": true}` returns `200` with the updated task
- `PUT /api/tasks/1/` needs the full body (`title` and `description` required)
- `DELETE /api/tasks/1/` returns `204 No Content` and also deletes its subtasks
- An unknown id returns `404`:

```json
{
  "error": {
    "code": "NOT_FOUND",
    "message": "Task not found",
    "details": [{ "field": "id", "issue": "no task with id 999" }]
  }
}
```

### Create a task from text (AI)

`POST /api/tasks/from-text/`

```json
{ "text": "Remind me to pay rent on the 1st of every month" }
```

Response `201 Created`

```json
{
  "id": 7,
  "title": "Pay rent",
  "description": "Remind me to pay rent on the 1st of every month",
  "completed": false,
  "due_date": "2026-12-01",
  "priority": "medium",
  "recurrence": "monthly",
  "parent": null,
  "subtask_count": 0,
  "created_at": "2026-11-29T18:05:00+05:30",
  "updated_at": "2026-11-29T18:05:00+05:30"
}
```

Other phrases the rule-based parser understands: `today`, `tomorrow`,
`day after tomorrow`, `in 3 days`, `in 2 weeks`, `next week`, `next month`,
weekdays (`on Friday`, `every Monday`), ordinals (`the 15th`), `5 March`,
`March 5th`, `2026-12-15`, `every day/week/month/year`, and priority words
(`urgent`, `asap`, `important` give `high`; `low priority`, `whenever` give `low`).

Bad parser output example (parser returned an empty title). Response `502`,
nothing is saved:

```json
{
  "error": {
    "code": "PARSER_OUTPUT_INVALID",
    "message": "Parser returned an invalid task; nothing was saved",
    "details": [{ "field": "title", "issue": "must not be empty" }]
  }
}
```

### Subtasks

`POST /api/tasks/3/subtasks/`

```json
{ "title": "Check fridge", "description": "See what is missing" }
```

Response `201 Created`: the new task with `"parent": 3`.

`GET /api/tasks/3/subtasks/` returns a paginated list of task 3's subtasks.

Trying to add a subtask to a subtask returns `400`:

```json
{
  "error": {
    "code": "SUBTASK_NESTING_NOT_ALLOWED",
    "message": "A subtask cannot have its own subtasks",
    "details": [{ "field": "id", "issue": "task 4 is already a subtask of task 3" }]
  }
}
```

### Breakdown (AI)

`POST /api/tasks/3/breakdown/` (no body needed). Task 3's title is *"Buy milk, eggs and bread"*.

Response `201 Created`

```json
{
  "parent": { "id": 3, "title": "Buy milk, eggs and bread", "subtask_count": 3, "...": "..." },
  "subtasks": [
    { "id": 8, "title": "Buy milk", "description": "Subtask of: Buy milk, eggs and bread", "parent": 3, "...": "..." },
    { "id": 9, "title": "Eggs", "parent": 3, "...": "..." },
    { "id": 10, "title": "Bread", "parent": 3, "...": "..." }
  ]
}
```

The rule-based breakdown splits on commas, `and` and `then` (title first, then
description). If nothing can be split it uses a template: *Plan / Do / Review*.
Every item is validated with `TaskSerializer` first; if any item is invalid,
none are saved and a `502` is returned.

### Priority endpoint

`GET /api/tasks/priority/high/` returns `200` with a paginated list.
`GET /api/tasks/priority/urgent/` returns `400` with code `INVALID_PRIORITY`.

---

## Idempotency

`POST /api/tasks/`, `POST /api/tasks/from-text/` and `POST /api/tasks/{id}/breakdown/`
accept an optional `Idempotency-Key` header.

| Situation | Result |
|---|---|
| New key | Request runs; a successful response is stored |
| Same key + same body | Stored response is returned (with header `Idempotent-Replayed: true`). Nothing is created and the parser is not called again |
| Same key + different body | `422` with code `IDEMPOTENCY_KEY_REUSED` |
| Request failed (e.g. 400) | Not stored, so the client can fix the body and retry with the same key |

```bash
curl -X POST http://localhost:8000/api/tasks/ \
  -H "Content-Type: application/json" -H "Idempotency-Key: abc-123" \
  -d '{"title":"Pay rent","description":"December"}'
# run the same command again -> same id, still only one row in tasks_task
```

The store is a module-level dictionary
`{key: {"body": ..., "response": ...}}` protected by a lock. It is cleared
when the server restarts and isn't shared between worker processes; a
production system would use Redis or a database table.

---

## Swapping the parser for an LLM

The views never call the rule-based parser directly. They call
`ai.get_text_parser()`, which returns a function with this signature:

```python
def parse_task_text(text: str, today: datetime.date) -> dict:
    """Return {"title": str, "description": str,
               "due_date": "YYYY-MM-DD" | None,
               "priority": "low" | "medium" | "high",
               "recurrence": "daily" | "weekly" | "monthly" | "yearly" | None}"""
```

and `break_down_task(task) -> list[dict]` returns subtask dicts with `title`,
`description`, `priority`, `due_date`.

To use a real model, write a function with the same signature (see
`parse_task_text_llm` in `tasks/ai.py`) and set `TASK_PARSER=llm`. No view code
changes. Whatever the function returns is validated by `TaskSerializer`
exactly like user input, so a bad model answer gives `502` and saves nothing.

---

## Testing

- **Postman / Echo API:** import `postman_collection.json` and run it with the
  Collection Runner (in order). It has 49 requests across 7 folders, each
  with status checks and error-shape checks.
- **Automated:** `python manage.py test` runs the same scenarios.
- **Debugging:** put a breakpoint in `parse_task_text` / `break_down_task`
  (`tasks/ai.py`) and run the server in debug mode to inspect the parsed data.
- **DB checks:** after a repeated idempotent request, and after deleting a
  parent, run `SELECT id, title, parent_id FROM tasks_task;` in your DB client.

### What the AI-generated checklist missed, and what I changed

> Cursor/ChatGPT for a checklist and compare it with this collection.

The first checklist from the AI assistant mostly covered the happy paths (create,
list, retrieve, update, delete) and one empty-title case. It missed:

1. **Impossible dates**: it tested `"abc"` but not `2026-02-30`, which looks valid but isn't.
2. **Strict booleans**: `"completed": "yes"` is accepted by DRF by default; I added a strict check.
3. **Unknown IDs on every method**: it only tested GET, not PUT/PATCH/DELETE or `/subtasks/`.
4. **Idempotency edge cases**: same key with a *different* body (422), and a failed request
   followed by a fixed retry with the same key.
5. **Bad parser output**: nothing checked that an empty title from the parser gives 502
   and saves no row. I tested it by temporarily making `parse_task_text` return `""`.
6. **Subtask of a subtask**, for both `/subtasks/` and `/breakdown/`.
7. **Error shape for framework errors**: invalid JSON, `?page=9999` and `?priority=urgent`
   returned DRF's default format, so I added a custom exception handler.
8. **Combined query**: filter + search + ordering + pagination in one request.

I added all of these to the Postman collection and to `tasks/tests.py`.
