---
name: new-module
description: Create a new feature module in homelab-api (e.g. shopping-lists, events, chores, expenses) with models, schemas, service, router, migration, tests and Postman folder, following docs/api-conventions.md. Use when the user asks to add or start a module from the family-system design.
---

# New module

Follow every step in order. Rule IDs refer to `docs/api-conventions.md`.

## 1. Agree the contract first
Before writing code, write out for the user and get confirmation:
- Resources, their fields and types (BODY-05 to BODY-10), and which are family-shared vs private (SEC-02).
- Endpoints: method, path (URL-01 to URL-07), status codes (HTTP-04), who may call each (SEC-03, SEC-04).
- Effects on other modules (CODE-04), e.g. "closing a list creates an expense".
- Events it emits (EVT-02, EVT-03) and who receives them.

## 2. Create the package
`src/homelab_api/modules/<module_name>/` (snake_case package; kebab-case URL):

| File | Contents |
|---|---|
| `__init__.py` | empty |
| `models.py` | ORM models: `class X(IdMixin, TimestampMixin, Base)`, plural snake_case `__tablename__`, `family_id` (+ `owner_id` if private), indexed FKs (DB-01, DB-04, DB-05) |
| `schemas.py` | `XCreate` / `XUpdate` (all optional) / `XOut` with `extra="forbid"` on inputs, `Field(description, examples)` (BODY-03, BODY-04, DOC-03); `XOut` uses `from_attributes=True` |
| `service.py` | async functions taking `session` + `current_user`; every query filtered by family/visibility; raise `NotFoundError` etc.; changes `emit(...)` an event and end with `commit_and_publish(...)` (CODE-02, CODE-03, SEC-02, ERR-05, EVT-01) |
| `router.py` | `APIRouter(prefix="/<kebab-name>", tags=["<kebab-name>"])`; thin handlers; `summary=`, docstring, `status_code=`, `responses=problem_responses(...)` naming the errors each route really raises; lists use `PageQuery` + `paginate` (CODE-02, DOC-02, HTTP-05, DOC-07, PAGE-01) |

Reuse `core/errors.py`, `core/pagination.py`, `core/models.py`. Do not write new error or pagination code.

## 3. Wire it up
- Mount the router in `src/homelab_api/api/router.py`.
- Import the models module in `alembic/env.py` so autogenerate sees it.

## 4. Migration (DB-02, DB-03)
`uv run alembic revision --autogenerate -m "add <module>"`, then **read the generated file**: check types, indexes, `downgrade()`. Run `uv run alembic upgrade head` and `uv run alembic downgrade -1 && uv run alembic upgrade head`.

## 5. Tests (TEST-01, TEST-02)
`tests/modules/test_<module>.py`: for each endpoint, success + 422 + 404 + forbidden role + other-family-gets-404, and the event each change emits with its audience (EVT-03).

## 6. Postman (TEST-03, DOC-05)
Folder `postman/collections/homelab-api/<kebab-name>/` with one request per endpoint and assertions on status and body. Follow `postman/skills/collection-schema-v3/SKILL.md`; then `postman collection lint postman/collections/homelab-api`.

## 7. Check
`uv run ruff format . && uv run ruff check . && uv run pytest`, run the Postman collection against the running API, then run the `api-reviewer` subagent on the diff and fix what it reports.
