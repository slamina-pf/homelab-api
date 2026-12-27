# homelab-api

The single API behind the family system on the homelab: users and roles, calendar,
shopping list, household chores, finances, notifications and, later, photos (Immich),
documents, recipes, health and a local AI assistant.

**Conventions:** [docs/api-conventions.md](docs/api-conventions.md)

**Stack:** FastAPI · SQLAlchemy 2 (async) · Alembic · PostgreSQL 17 · Redis 7 · uv · Docker Compose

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
garage/garage.toml     object store config (no secrets; those come from .env)
docs/api-conventions.md  the API standard every change follows (rules with sources)
.claude/               Claude Code skills, review/docs subagents and hooks
```

## Run it

```sh
cp .env.example .env              # then set the passwords and keys (see the comments in it)
docker compose up -d --build      # API on http://localhost:8000, docs at /docs
```

Uploaded files (avatars, documents, receipts) live in [Garage](https://garagehq.deuxfleurs.fr/),
an S3-compatible object store that runs as the `garage` service. On first start it creates
its bucket and the API's access key from `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY`. Files
are only ever served through the API (`GET /api/v1/files/{id}/content`), which checks who
may see them; Garage's port is bound to localhost only.

**Backups** must cover the `garagemeta` and `garagedata` volumes as well as `pgdata`: the
database holds each file's metadata and the volumes hold its bytes. Back them up together
(stop the `garage` service, or snapshot both at the same time) so they match.

## Accounts

There is no sign-up. Create the family and its first ADMIN on the server; the command
asks for the password:

```sh
docker compose exec api homelab-api create-admin --family "Familia Pérez" --username mama --display-name "Mamá"
```

After that, the ADMIN adds family members in the app (`POST /api/v1/users`). To reset a
forgotten password (this also signs the user out everywhere):

```sh
docker compose exec api homelab-api set-password --username sofia
```

Security events (sign-ins, password changes, member changes) are in
`GET /api/v1/audit-events` for ADMINs. Delete the ones older than `AUDIT_RETENTION_DAYS`
(365 by default) with a daily cron job or timer:

```sh
docker compose exec api homelab-api prune-audit
```

Live updates (`GET /api/v1/events`) save each event in PostgreSQL. Delete the ones older
than `EVENT_RETENTION_DAYS` (30 by default) the same way:

```sh
docker compose exec api homelab-api prune-events
```

Sign in with `POST /api/v1/sessions` and send the returned token as
`Authorization: Bearer <token>`. Sessions are stored in PostgreSQL and cached in Redis;
they expire after 30 days without use and 90 days after sign-in.

Sign-in is rate-limited per user and device IP. If the API sits behind a reverse proxy,
set `FORWARDED_ALLOW_IPS` to the proxy's address so the limits see real client IPs;
Compose trusts the Docker network gateway (`172.29.53.1`) by default.

## Develop on your PC

```sh
uv sync                           # creates .venv with all dependencies
docker compose up -d db redis garage   # PostgreSQL, Redis and the object store
uv run alembic upgrade head
uv run homelab-api create-admin --family "Dev" --username admin --display-name Admin
uv run uvicorn homelab_api.main:app --reload --timeout-graceful-shutdown 1
```

## Checks

```sh
uv run ruff check . && uv run ruff format --check .
uv run pytest                     # needs the db and redis containers running
postman collection run postman/collections/homelab-api \
  -e postman/environments/local.environment.yaml \
  --env-var adminUsername=admin --env-var adminPassword=<password>
```

## Migrations

```sh
uv run alembic revision --autogenerate -m "add users"   # after changing models
uv run alembic upgrade head
```

New models must be imported in `alembic/env.py` so autogenerate sees them.
