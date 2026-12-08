# homelab-api

The single API behind the family system on the homelab: users and roles, calendar,
shopping list, household chores, finances, notifications and, later, photos (Immich),
documents, recipes, health and a local AI assistant.

**Conventions:** [docs/api-conventions.md](docs/api-conventions.md)

**Stack:** FastAPI · SQLAlchemy 2 (async) · Alembic · PostgreSQL 17 · uv · Docker Compose

## Layout

```
src/homelab_api/
  main.py              app factory
  core/                settings, database, errors, pagination, model mixins, middleware
  api/router.py        mounts every module under /api/v1
  modules/<name>/      one package per module: models, schemas, service, router
alembic/               database migrations
tests/                 pytest
postman/               Postman collections (v3 YAML), environments, agent skills
docs/api-conventions.md  the API standard every change follows (rules with sources)
.claude/               Claude Code skills, review/docs subagents and hooks
```

## Run it

```sh
cp .env.example .env              # then change POSTGRES_PASSWORD and DATABASE_URL
docker compose up -d --build      # API on http://localhost:8000, docs at /docs
```

## Develop on your PC

```sh
uv sync                           # creates .venv with all dependencies
docker compose up -d db           # only PostgreSQL
uv run alembic upgrade head
uv run uvicorn homelab_api.main:app --reload
```

## Checks

```sh
uv run ruff check . && uv run ruff format --check .
uv run pytest                     # needs the db container running
postman collection run postman/collections/homelab-api \
  -e postman/environments/local.environment.yaml
```

## Migrations

```sh
uv run alembic revision --autogenerate -m "add users"   # after changing models
uv run alembic upgrade head
```

New models must be imported in `alembic/env.py` so autogenerate sees them.
