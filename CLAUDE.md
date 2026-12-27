# homelab-api

Single API for the family system on the homelab (design: "Sistema familiar: módulos y
funciones" doc). FastAPI · SQLAlchemy 2 async · Alembic · PostgreSQL 17 · Redis 7 · uv · Docker Compose.
Python 3.13.

## Conventions

Every API change follows `docs/api-conventions.md`. Cite rule IDs (e.g. SEC-02) in reviews
and PR descriptions. If a change needs to break a rule, say so and add it to §15 (deviations)
instead of silently ignoring it.

@docs/api-conventions.md

## Commands

```sh
uv sync                                    # install deps
uv run ruff format . && uv run ruff check . # style + docstrings
uv run pytest                              # needs: docker compose up -d db redis garage
uv run alembic revision --autogenerate -m "<message>"   # then READ the file
uv run alembic upgrade head
postman collection run postman/collections/homelab-api \
  -e postman/environments/local.environment.yaml --report-events=false \
  --env-var adminUsername=<admin> --env-var adminPassword=<password>
postman collection lint postman/collections/homelab-api
```

Docker: if `docker` says permission denied in this session, run commands through a bash
script piped into `newgrp docker` (`sg` is not installed).

## Shared building blocks (reuse, don't reimplement)

- Errors: `core/errors.py`: raise `NotFoundError`, `ConflictError`, `ForbiddenError`,
  `BadRequestError`, `UnauthorizedError`, `TooManyRequestsError`, `ServiceUnavailableError`
  from services;
  `problem_responses(...)` in the route decorator documents them (422 is automatic). Pass
  every error the route can return, built exactly as it is raised, e.g.
  `problem_responses(*AUTH_ERRORS, NotFoundError("Session not found."))`, so `/docs` shows
  each one's real status, code and detail (DOC-07). Shared ones: `AUTH_ERRORS` and
  `forbidden_error()` in `modules/auth/deps.py`, `PAGINATION_ERRORS`,
  `FailureLimit.documented_errors()`.
  The test client fails any test that gets an error the docs don't show.
- Free text: add `NO_NUL` (`core/text.py`) to every stored free-text field; PostgreSQL rejects U+0000.
- Pagination: `core/pagination.py`: `PageQuery` dependency, `paginate()`, `Page[T]`.
- Models: `core/models.py`: `IdMixin` (UUIDv7), `TimestampMixin`.
- Request ID and access log: `core/middleware.py`; every `homelab_api.*` log line carries
  the request ID (`core/logging.py`). Use `logging.getLogger(__name__)`.
- Module template: `modules/health/` (schemas.py, service.py, thin router.py).
- Auth: `modules/auth/deps.py`: take `caller: CurrentUser` in every protected route and pass
  it to services; `require_permission("<module>.<action>")` for role checks, with the
  role → permission table in `modules/auth/permissions.py`. Services filter by
  `caller.family_id` (SEC-02).
- Visibility: owned rows use `FamilyOwnedMixin` (`core/visibility.py`: `family_id`,
  `owner_id`, `visibility` FAMILY/PRIVATE/SHARED). Filter reads with
  `sharing.service.visible_to(Model, caller)`, check writes with `can_modify(row, caller,
  "<module>.write")` (or `can_contribute` for a row's contents, like a list's items), manage shares with `set_shares` / `delete_shares` (SEC-02).
- Files: store uploads with `files.service.store(...)` (size cap, type sniffed from the
  bytes against the purpose's allowlist, avatars re-encoded), keep the returned `File.id`;
  delete with `files.service.delete(...)`. Never call the object store directly. Upload
  routes document `*files.service.STORE_ERRORS`. Downloads: `GET /files/{file_id}/content`.
- Redis: `core/redis.py` (`get_redis` dependency, `key(...)` for namespaced keys). Redis is a
  cache and coordinator, never the only copy of data; Postgres is the source of truth.
- Audit log: `modules/audit/service.py` `record(...)` for security events (sign-ins,
  password and member changes). Call it before the commit of the change it describes;
  it never commits. Routers pass `meta: RequestInfo` (`core/request_meta.py`: client IP
  and user agent) down to services. Never put secrets in `details`.
- Events and live updates: `modules/events/service.py`. Next to a change call
  `emit(session, caller, "<resource>.<action>", resource_type=..., resource_id=...,
  permission="<module>.read", audience=await sharing.service.audience_of(session, row))`,
  then `commit_and_publish(session, redis)` instead of `session.commit()` (EVT-01 to EVT-06).
- Rate limits: `core/ratelimit.py` `FailureLimit` (Redis-backed, shared across replicas).
- Accounts: no sign-up. `uv run homelab-api create-admin` / `set-password` (`cli.py`);
  after that, ADMINs add members with `POST /api/v1/users`.
- Tests: `tests/conftest.py` has `make_user`, `login`, `bearer`, `BrokenRedis`.

## Workflow

- New module → `new-module` skill. New or changed endpoint → `new-endpoint` skill.
- Before finishing API work, run the `api-reviewer` subagent on the diff.
- Docs, docstrings, OpenAPI examples, Postman docs → `docs-writer` subagent.
- Never commit to `main`; Conventional Commits messages.

@AGENTS.md
