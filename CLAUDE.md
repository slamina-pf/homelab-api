# homelab-api

Single API for the family system on the homelab (design: "Sistema familiar: módulos y
funciones" doc). FastAPI · SQLAlchemy 2 async · Alembic · PostgreSQL 17 · uv · Docker Compose.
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
uv run pytest                              # needs: docker compose up -d db
uv run alembic revision --autogenerate -m "<message>"   # then READ the file
uv run alembic upgrade head
postman collection run postman/collections/homelab-api \
  -e postman/environments/local.environment.yaml --report-events=false
postman collection lint postman/collections/homelab-api
```

Docker: if `docker` says permission denied in this session, run commands through a bash
script piped into `newgrp docker` (`sg` is not installed).

## Shared building blocks (reuse, don't reimplement)

- Errors: `core/errors.py`: raise `NotFoundError`, `ConflictError`, `ForbiddenError`,
  `BadRequestError`, `UnauthorizedError`, `TooManyRequestsError` from services;
  `problem_responses(404, 409)` in the route decorator documents them (422 is automatic).
- Pagination: `core/pagination.py`: `PageQuery` dependency, `paginate()`, `Page[T]`.
- Models: `core/models.py`: `IdMixin` (UUIDv7), `TimestampMixin`.
- Request ID and access log: `core/middleware.py`; every `homelab_api.*` log line carries
  the request ID (`core/logging.py`). Use `logging.getLogger(__name__)`.
- Module template: `modules/health/` (schemas.py, service.py, thin router.py).

## Workflow

- New module → `new-module` skill. New or changed endpoint → `new-endpoint` skill.
- Before finishing API work, run the `api-reviewer` subagent on the diff.
- Docs, docstrings, OpenAPI examples, Postman docs → `docs-writer` subagent.
- Never commit to `main`; Conventional Commits messages.

@AGENTS.md
