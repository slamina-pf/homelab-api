# homelab-api conventions

How every endpoint, schema, table and test in this API is designed. Each rule has an ID
(cite it in reviews), a level, and the published source it comes from.

**Levels** follow [RFC 2119] / [RFC 8174]: **MUST** = required, a review blocks on it.
**SHOULD** = default; deviating needs a reason written in the code or the PR.
**MAY** = optional.

**Primary source** is the [Zalando RESTful API Guidelines][Z] (numbers after it, like `[Z] 118`, are its
rule numbers). Where Zalando is silent or doesn't fit a single-owner homelab API, the rule
names the source used instead. Deliberate deviations are listed in [§15](#15-deviations-from-the-sources);
every source, with its version and an archived copy, is in [§16](#16-sources).

---

## 1. Resources and URLs

| ID | Level | Rule | Source |
|---|---|---|---|
| URL-01 | MUST | Paths are nouns for resources, never verbs: `POST /shopping-lists`, not `POST /createShoppingList`. | [Z] 143, [AIP-121] |
| URL-02 | MUST | Collection names are plural: `/events`, `/expenses`. | [Z] 134 |
| URL-03 | MUST | Path segments are kebab-case: `/shopping-lists`, `/house-chores`. | [Z] 129 |
| URL-04 | MUST | Path parameters are snake_case and named after the resource: `/shopping-lists/{list_id}/items/{item_id}`. | [Z] 130 |
| URL-05 | SHOULD | At most two levels of nesting. Deeper things get their own top-level collection with a filter: `/items?list_id=…`, not `/families/{id}/lists/{id}/items/{id}/comments`. | [Z] 147, 145 |
| URL-06 | SHOULD | An action that isn't create/read/update/delete is a sub-resource noun or a custom method with `:`: `POST /chore-swaps` or `POST /shopping-lists/{list_id}:close`. | [AIP-136] |
| URL-07 | MUST | Every route lives under `/api/v{major}` (currently `/api/v1`). | [AIP-185], see DEV-01 |

## 2. Methods and status codes

| ID | Level | Rule | Source |
|---|---|---|---|
| HTTP-01 | MUST | Use methods by their meaning: `GET` reads and never changes state; `POST` creates (or runs a custom method); `PATCH` partially updates; `PUT` replaces whole; `DELETE` removes. | [RFC 9110] §9, [Z] 148 |
| HTTP-02 | MUST | `GET`, `PUT`, `DELETE` are idempotent: repeating them has the same effect as doing it once. | [RFC 9110] §9.2.2, [Z] 149 |
| HTTP-03 | MUST | `PATCH` bodies use JSON Merge Patch semantics: send only the fields to change; `null` clears a field. Implement with `model_dump(exclude_unset=True)`. | [RFC 7396], [Z] 148 |
| HTTP-04 | MUST | Use the most specific official status code, from this set: | [Z] 243, 220, 150 |

| Code | When |
|---|---|
| 200 OK | Read or update that returns a body |
| 201 Created | Create; MUST include a `Location` header with the new resource URL ([RFC 9110] §15.3.2) |
| 202 Accepted | Work queued for later (OCR, AI jobs) |
| 204 No Content | Delete, or update that returns nothing |
| 400 Bad Request | Malformed request the validator can't express (bad cursor) |
| 401 Unauthorized | No or invalid credentials |
| 403 Forbidden | Authenticated, but the role isn't allowed this action on a resource they can see |
| 404 Not Found | Doesn't exist **or** the caller may not know it exists (see SEC-02) |
| 409 Conflict | State conflict: duplicate, already closed, version mismatch |
| 413 Content Too Large | Upload bigger than `MAX_UPLOAD_BYTES` |
| 415 Unsupported Media Type | Upload whose actual content (sniffed, not the declared type) isn't accepted |
| 422 Unprocessable Content | Body/query failed validation |
| 429 Too Many Requests | Rate limited; include `Retry-After` ([Z] 153) |
| 500 / 503 | Server bug / dependency down (DB, Immich) |

| ID | Level | Rule | Source |
|---|---|---|---|
| HTTP-05 | MUST | Every route declares its success `status_code` and its error responses in the decorator (`responses={404: …}`), so they appear in OpenAPI. | [Z] 151 |
| HTTP-06 | SHOULD | Creates that clients may retry (closing a purchase, recording a payment) accept an `Idempotency-Key` header; a repeat with the same key returns the first result. | [Z] 230, 229 |
| HTTP-07 | MAY | Support `ETag` + `If-Match` on resources edited by several people at once (shopping lists, notes) to prevent lost updates. | [Z] 182, [RFC 9110] §13 |

## 3. Request and response bodies

| ID | Level | Rule | Source |
|---|---|---|---|
| BODY-01 | MUST | JSON only, and the top level is always an object, never a bare array (`{"items": [...]}`). | [Z] 167, 110 |
| BODY-02 | MUST | Property names and query parameters are snake_case. | [Z] 118, 130 |
| BODY-03 | MUST | Each resource has separate Pydantic schemas: `XCreate`, `XUpdate` (all fields optional), `XOut`. ORM models are never returned directly. | [OWASP] API3 (mass assignment / excessive exposure) |
| BODY-04 | MUST | Input schemas forbid unknown fields (`model_config = ConfigDict(extra="forbid")`), so a client can't set `family_id`, `owner_id` or `role`. | [OWASP] API3 |
| BODY-05 | MUST | Dates and times are RFC 3339 strings with timezone, stored as `timestamptz`, returned in UTC (`2026-12-08T15:04:05Z`). Pure dates (birthdays) are `date` (`2026-12-08`). | [RFC 3339], [Z] 169 |
| BODY-06 | SHOULD | Time fields are named `<verb>_at` (`created_at`, `due_at`); date fields `<noun>_date` / `<verb>_on` (`birth_date`, `expires_on`). | [Z] 235 |
| BODY-07 | MUST | Money is an object `{"amount": "125.50", "currency": "GTQ"}`: amount is a decimal string, currency is ISO 4217. Never floats. Stored as `numeric(12,2)`. | [Z] 173 |
| BODY-08 | MUST | `null` and an absent field mean the same thing in responses. Booleans are never `null`. Empty lists are `[]`, never `null`. | [Z] 123, 122, 124 |
| BODY-09 | SHOULD | Enum values are UPPER_SNAKE_CASE strings (`"IN_PROGRESS"`, `"DONE"`). | [Z] 240 |
| BODY-10 | MUST | IDs are UUID strings in the API. | [Z] 174, see DEV-03 |

## 4. Errors

| ID | Level | Rule | Source |
|---|---|---|---|
| ERR-01 | MUST | Every error response is `application/problem+json` with `type`, `title`, `status`, `detail`, `instance`. Handled centrally in `core/errors.py`; endpoints just `raise`. | [RFC 9457], [Z] 176 |
| ERR-02 | MUST | Add a stable machine-readable `code` (UPPER_SNAKE_CASE, e.g. `LIST_ALREADY_CLOSED`) that the frontend can switch on; `title`/`detail` are for humans. | [RFC 9457] §3.2 (extension members) |
| ERR-03 | MUST | Validation errors return **all** problems at once in `errors: [{"field": "items.0.quantity", "message": "..."}]`. Body fields have no prefix; query and path parameters start with `query.` / `path.` (`query.limit`). | [Postman best practices], [RFC 9457] §3 |
| ERR-04 | MUST NOT | Never expose stack traces, SQL, file paths or internal hostnames. Unexpected errors log the details server-side and return a generic 500 with the request ID. | [Z] 177, [OWASP] API8 |
| ERR-05 | MUST | Business errors are raised as `ApiError` subclasses from the service layer (e.g. `NotFoundError`, `ConflictError`), never `HTTPException` from services. | §8, keeps services HTTP-free |

Example:

```json
{
  "type": "https://homelab.local/problems/conflict",
  "title": "Conflict",
  "status": 409,
  "detail": "The shopping list is already closed.",
  "instance": "/api/v1/shopping-lists/0193…:close",
  "code": "LIST_ALREADY_CLOSED",
  "request_id": "6f1c…"
}
```

## 5. Pagination, filtering, sorting

| ID | Level | Rule | Source |
|---|---|---|---|
| PAGE-01 | MUST | Every list endpoint is paginated from its first version. Adding pagination later is a breaking change. | [Z] 159, [AIP-158] |
| PAGE-02 | SHOULD | Use cursor pagination: `?limit=50&cursor=<opaque>`. Response: `{"items": [...], "next_cursor": "..."}`; `next_cursor` is `null` on the last page. Use `core/pagination.py`. | [Z] 160, 137, [AIP-158] |
| PAGE-03 | MUST | Cursors are opaque (base64 of the sort key); clients never build them. `limit` defaults to 50, max 200. | [AIP-158] |
| PAGE-04 | SHOULD | Don't return total counts by default; they're expensive and go stale. | [Z] 254 |
| PAGE-05 | MUST | Use the conventional query parameter names: `q` (search), `sort` (`sort=-due_at,title`; `-` = descending), `fields`, `limit`, `cursor`. Filters are named after the response field: `?status=DONE&assignee_id=…`. | [Z] 137, 236 |

## 6. Auth, roles and data isolation

| ID | Level | Rule | Source |
|---|---|---|---|
| SEC-01 | MUST | Every route requires authentication except `/api/v1/health`, sign-in (`POST /api/v1/sessions`) and the OpenAPI docs. Use the shared `CurrentUser` dependency (`modules/auth/deps.py`); never parse tokens inside a route. | [Z] 104, [OWASP] API2 |
| SEC-02 | MUST | **Object-level authorization on every query.** Every family-owned table has `family_id` (and `owner_id` where private); every service query filters by the caller's family and visibility. Tables with owned rows use `FamilyOwnedMixin` (`core/visibility.py`); reads filter with `sharing.service.visible_to(Model, caller)` and writes check `sharing.service.can_modify(...)`, or `can_contribute(...)` for what's inside a row people work on together (a list's items), never hand-written conditions. A resource the caller can't see returns **404**, not 403, so IDs can't be probed. | [OWASP] API1 (BOLA) |
| SEC-03 | MUST | Role checks (ADMIN, ADULT, CHILD, GUEST) use the shared `require_permission(...)` dependency, defined once in `modules/auth/deps.py`. Never compare role strings inside an endpoint. | [Z] 105, [OWASP] API5 |
| SEC-04 | MUST | Permissions are named `<module>.<action>` (`finances.read`, `finances.write`, `chores.approve`) and mapped to roles in one table (`modules/auth/permissions.py`). | [Z] 225 (adapted) |
| SEC-05 | MUST | Secrets come from environment variables, never committed. `.env` is git-ignored; `.env.example` documents every variable. | [12F] III |
| SEC-06 | SHOULD | Rate-limit login and other expensive endpoints; respond 429 with `Retry-After`. Use `core/ratelimit.py` (stored in Redis, so limits hold across replicas). | [OWASP] API4, [Z] 153 |
| SEC-07 | MUST | Calls to Immich, Ollama, CalDAV etc. go through one client class per service with timeouts set; responses from them are validated like user input. | [OWASP] API10 |

## 7. Database and migrations

| ID | Level | Rule | Source |
|---|---|---|---|
| DB-01 | MUST | Models inherit `Base` + `IdMixin` + `TimestampMixin` from `core/models.py`: UUIDv7 primary key, `created_at`/`updated_at` as `timestamptz`. | [RFC 9562] (UUIDv7), BODY-05 |
| DB-02 | MUST | Every model change ships with an Alembic migration in the same commit, generated with `--autogenerate` and **read before committing**. | Alembic docs |
| DB-03 | MUST | Migrations have a working `downgrade()`, or a comment saying why it's impossible. | Alembic docs |
| DB-04 | MUST | Table names are plural snake_case (`shopping_lists`); foreign keys are `<singular>_id` with an index. Constraint names come from the naming convention in `core/db.py`. | SQLAlchemy docs (naming conventions) |
| DB-05 | MUST | Money is `Numeric(12, 2)`, never `Float`. | BODY-07 |
| DB-06 | SHOULD | Use soft delete (`deleted_at`) only where the doc needs history or undo (finances, documents). Everything else is hard deleted. | Design choice |

## 8. Code layout

| ID | Level | Rule | Source |
|---|---|---|---|
| CODE-01 | MUST | One package per module: `src/homelab_api/modules/<name>/` with `models.py`, `schemas.py`, `service.py`, `router.py` (+ `deps.py`, `clients.py` if needed). | [FastAPI: Bigger Applications][FA-big] |
| CODE-02 | MUST | Routers are thin: parse input, call one service function, return the result. Business rules, permissions-by-data and DB queries live in `service.py`. | Separation of concerns |
| CODE-03 | MUST | Services take a session and the current user as arguments, know nothing about HTTP, and raise `ApiError`s. | ERR-05 |
| CODE-04 | MUST | Modules talk to each other through the other module's `service.py`, never its models or router. Cross-module effects ("closing a purchase records an expense") are explicit service calls. | Design doc: "módulos se hablan entre sí" |
| CODE-05 | MUST | All I/O is `async` (`AsyncSession`, `httpx.AsyncClient`). No blocking calls in request handlers. | FastAPI docs: async |
| CODE-06 | MUST | Configuration only through `core/config.py` `Settings`. | [12F] III |
| CODE-07 | MUST | Style: PEP 8 via `ruff format` and `ruff check`; type hints on every function. | [PEP 8] |

### Events and live updates

One system for every module (`modules/events/service.py`): events are saved in PostgreSQL
with the change, announced through Redis Pub/Sub and streamed to browsers by
`GET /api/v1/events`.

| ID | Level | Rule | Source |
|---|---|---|---|
| EVT-01 | MUST | A service that changes something other members can have on screen calls `emit(...)` in the same transaction and finishes with `commit_and_publish(session, redis)`, so the event exists exactly when its change does. Never publish to Redis directly. | Transactional outbox |
| EVT-02 | MUST | Event types are `<resource>.<action>`, singular snake_case and past tense: `shopping_item.checked`, `chore.completed`. | Design choice |
| EVT-03 | MUST | Every event names the `<module>.read` permission and the audience allowed to receive it. For `FamilyOwnedMixin` rows the audience is `sharing.service.audience_of(...)`; when access shrinks or the row is deleted, join it with the audience from before (`merge_audiences`). | [OWASP] API1 (SEC-02) |
| EVT-04 | MUST | Clients are told *what* to load again, never the data. `payload` is only for background consumers, and never holds secrets. | SEC-02 |
| EVT-05 | MUST | Consumers tolerate repeated events and don't rely on their order. | At-least-once delivery |
| EVT-06 | MUST | An effect that must happen with the change is a direct service call (CODE-04), not an event. Events are for screens, and for work that may happen a moment later. | CODE-04 |

## 9. Docstrings and API documentation

| ID | Level | Rule | Source |
|---|---|---|---|
| DOC-01 | MUST | Every public module, class and function has a docstring in Google style (`Args:`, `Returns:`, `Raises:`). Enforced by ruff `D` rules. | [PEP 257], [Google style] |
| DOC-02 | MUST | Every route has a `summary` (short, imperative: "Create a shopping list"), and its docstring becomes the OpenAPI `description`: what it does, who may call it, side effects on other modules. | [Z] 101, [OAS] |
| DOC-03 | MUST | Every schema field that isn't obvious has `Field(description=..., examples=[...])`. Every schema has at least one example. | [OAS], [Z] 101 |
| DOC-04 | SHOULD | Comments explain *why*, not *what*. No comments that repeat the code. | [PEP 8] (comments) |
| DOC-05 | MUST | The OpenAPI spec (`/openapi.json`) is the contract. Postman requests and docs are built from it, not written separately. | [Z] 100, 101 (API first) |
| DOC-06 | MUST | Tags group routes by module (`tags=["shopping-lists"]`) so Postman folders and `/docs` sections line up. | [OAS] |
| DOC-07 | MUST | `/docs` shows every error a route can return, each as its own example with the real `status`, `code` and `detail`, never a shared or made-up example (a 401 must not show a 404 body). Pass `problem_responses(...)` the errors exactly as the code raises them; reuse the shared ones instead of retyping them: `*AUTH_ERRORS` and `forbidden_error()` (`modules/auth/deps.py`), `*PAGINATION_ERRORS` (`core/pagination.py`), `*LIMIT.documented_errors()` (`core/ratelimit.py`). Errors sharing a status become separate named examples (e.g. 401 `INVALID_TOKEN` and `SESSION_EXPIRED`). The test client in `tests/conftest.py` fails any test that receives an error the docs don't show. | [OAS] (Response Object examples), [RFC 9457], ERR-02 |

## 10. Testing

| ID | Level | Rule | Source |
|---|---|---|---|
| TEST-01 | MUST | Every endpoint has pytest tests for: success, validation error (422), not found (404), and forbidden for a role that shouldn't have access. | [OWASP] API1/API5, [Postman best practices] |
| TEST-02 | MUST | Every endpoint that touches family data has a test proving a user from another family gets 404. | [OWASP] API1 |
| TEST-03 | MUST | Every endpoint has a Postman request under `postman/collections/homelab-api/<tag>/` with assertions on status, body shape and key fields. | Postman api-testing skill |
| TEST-04 | MUST | CI runs ruff, migrations, pytest and the Postman collection; a red CI blocks merge. | — |

## 11. Versioning, compatibility and deprecation

| ID | Level | Rule | Source |
|---|---|---|---|
| VER-01 | MUST | Don't break clients. Allowed without a new version: adding endpoints, adding optional request fields, adding response fields, adding enum values (clients must tolerate unknown ones). | [Z] 106, 107, 108, 112 |
| VER-02 | MUST | Breaking changes (removing or renaming a field, changing a type, making a field required, changing auth rules) need a new major path `/api/v2` running alongside v1. | [AIP-185], see DEV-01 |
| VER-03 | SHOULD | Deprecated endpoints are marked `deprecated=True` in OpenAPI and return `Deprecation` and `Sunset` headers. | [Z] 187, 189, [RFC 9745], [RFC 8594] |
| VER-04 | MUST | The app version in `pyproject.toml` follows SemVer. | [SemVer], [Z] 116 |

## 12. Observability

| ID | Level | Rule | Source |
|---|---|---|---|
| OBS-01 | MUST | Every response carries `X-Request-ID` (taken from the incoming request, otherwise generated); it appears in every log line and every problem response. | [Z] 233 (adapted, see DEV-04) |
| OBS-02 | MUST | Log one line per request: method, path, status, duration, request ID, user ID. Never log tokens, passwords or health data. | [OWASP] API8 |
| OBS-03 | MUST | `/api/v1/health` checks every hard dependency (PostgreSQL, Redis) and returns 503 if one is down. | — |

## 13. Git and commits

| ID | Level | Rule | Source |
|---|---|---|---|
| GIT-01 | MUST | Work on branches, never commit to `main` directly; merge through PRs. | — |
| GIT-02 | SHOULD | Commit messages follow Conventional Commits: `feat(shopping-lists): add close endpoint`. | [CC] |

## 14. Security checklist (OWASP API Top 10, 2023)

| Risk | Covered by |
|---|---|
| API1 Broken Object Level Authorization | SEC-02, TEST-02 |
| API2 Broken Authentication | SEC-01, SEC-06 |
| API3 Broken Object Property Level Authorization | BODY-03, BODY-04 |
| API4 Unrestricted Resource Consumption | PAGE-03 (max limit), SEC-06 |
| API5 Broken Function Level Authorization | SEC-03, SEC-04, TEST-01 |
| API6 Unrestricted Access to Sensitive Business Flows | HTTP-06, SEC-06 |
| API7 Server Side Request Forgery | SEC-07 (only configured service URLs, never user-supplied URLs except recipe import, which must be validated) |
| API8 Security Misconfiguration | ERR-04, OBS-02, Tailscale-only access |
| API9 Improper Inventory Management | DOC-05, VER-03 |
| API10 Unsafe Consumption of APIs | SEC-07 |

## 15. Deviations from the sources

| ID | Deviation | Why |
|---|---|---|
| DEV-01 | Zalando forbids URL versioning (`MUST not use URL versioning`, [Z] 115) and prefers media-type versioning. We use `/api/v1`, as Google recommends ([AIP-185]). | Single owner, one PWA client; a visible version in the URL is simpler to route, proxy and test in Postman. VER-01 keeps v2 rare, matching Zalando's intent ([Z] 113). |
| DEV-02 | Pagination returns `next_cursor` instead of Zalando's link object (`self`/`next` URLs, [Z] 161, 248, both SHOULD). | Simpler for the PWA and Postman; the cursor is still opaque. |
| DEV-03 | Zalando says "only use UUIDs if necessary" ([Z] 144). We always use UUIDs. | Sequential IDs leak counts and invite ID probing across families ([OWASP] API1); UUIDv7 keeps index order. |
| DEV-04 | Request tracing uses `X-Request-ID`, not Zalando's `X-Flow-ID` ([Z] 233). | It's what reverse proxies (Caddy, Traefik) and most tools already use. |
| DEV-05 | `/api/v1/health` answers 503 with its normal health body, not problem+json (ERR-01). | Monitors and Docker read which dependency failed from the same fields in both cases; it's a status report, not an error about the request. |
| DEV-06 | `GET /api/v1/events` answers `text/event-stream`, not JSON (BODY-01), and isn't paginated. | It's an open stream of notices, not a resource. Server-Sent Events are plain HTTP and need no second protocol, unlike WebSockets. |

## 16. Sources

Every rule above is written out in full in this document, so the rules still apply even if
a link breaks. The sources are the evidence for each rule, not needed to read it.

**Stability** says how much a source can change:
- **Fixed:** published once and never edited. RFCs are only replaced by a newer RFC, which the RFC page then names ("Obsoleted by").
- **Versioned:** we cite one specific version, which doesn't change.
- **Living:** edited over time. Zalando is pinned to the commit the rule numbers were checked against; the others link to an archived copy.

If a link is dead, use the **Archived copy** column (Internet Archive snapshot). A weekly
link check (`.github/workflows/links.yml`) reports broken links.

| Tag | Source | Version cited | Stability | Archived copy |
|---|---|---|---|---|
| RFC 2119 | Key words for use in RFCs to Indicate Requirement Levels | RFC 2119 (1997) | Fixed | [2026-05-20](https://web.archive.org/web/20260520153359/https://www.rfc-editor.org/rfc/rfc2119) |
| RFC 8174 | Ambiguity of Uppercase vs Lowercase in RFC 2119 Key Words | RFC 8174 (2017) | Fixed | [2026-05-20](https://web.archive.org/web/20260520015530/https://www.rfc-editor.org/rfc/rfc8174) |
| RFC 9110 | HTTP Semantics | RFC 9110 (2022) | Fixed | [2026-05-20](https://web.archive.org/web/20260520194653/https://www.rfc-editor.org/rfc/rfc9110) |
| RFC 7396 | JSON Merge Patch | RFC 7396 (2014) | Fixed | [2026-02-06](https://web.archive.org/web/20260206212129/https://www.rfc-editor.org/rfc/rfc7396) |
| RFC 3339 | Date and Time on the Internet: Timestamps | RFC 3339 (2002) | Fixed | [2026-05-15](https://web.archive.org/web/20260515033607/https://www.rfc-editor.org/rfc/rfc3339) |
| RFC 9457 | Problem Details for HTTP APIs | RFC 9457 (2023) | Fixed | [2026-05-14](https://web.archive.org/web/20260514123618/https://www.rfc-editor.org/rfc/rfc9457) |
| RFC 9562 | Universally Unique IDentifiers (UUIDs), incl. UUIDv7 | RFC 9562 (2024) | Fixed | [2026-05-17](https://web.archive.org/web/20260517204516/https://www.rfc-editor.org/rfc/rfc9562) |
| RFC 8594 | The Sunset HTTP Header Field | RFC 8594 (2019) | Fixed | [2026-05-14](https://web.archive.org/web/20260514123619/https://www.rfc-editor.org/rfc/rfc8594) |
| RFC 9745 | The Deprecation HTTP Response Header Field | RFC 9745 (2025) | Fixed | [2025-10-17](https://web.archive.org/web/20251017135628/https://www.rfc-editor.org/rfc/rfc9745) |
| Z | Zalando RESTful API and Event Guidelines | Commit [`e2d5eaa`](https://github.com/zalando/restful-api-guidelines/tree/e2d5eaa4be91366fd031c7d56ea85a37c9ccb7a1) (2026-11-30); rule numbers checked 2026-12-08 | Living, pinned | [2026-11-26](https://web.archive.org/web/20261126045927/https://opensource.zalando.com/restful-api-guidelines/) |
| AIP-121 | Google AIP-121: Resource-oriented design | As of 2026-12-08 | Living | [2026-10-27](https://web.archive.org/web/20261027160221/https://google.aip.dev/121) |
| AIP-136 | Google AIP-136: Custom methods | As of 2026-12-08 | Living | [2026-11-17](https://web.archive.org/web/20261117073426/https://google.aip.dev/136) |
| AIP-158 | Google AIP-158: Pagination | As of 2026-12-08 | Living | [2026-11-17](https://web.archive.org/web/20261117073415/https://google.aip.dev/158) |
| AIP-185 | Google AIP-185: API versioning | As of 2026-12-08 | Living | [2026-11-17](https://web.archive.org/web/20261117073441/https://google.aip.dev/185) |
| OWASP | OWASP API Security Top 10 | 2023 edition | Versioned | [2026-09-03](https://web.archive.org/web/20260903085910/https://owasp.org/API-Security/editions/2023/en/0x11-t10/) |
| OAS | OpenAPI Specification | 3.1.0 | Versioned | [2026-12-03](https://web.archive.org/web/20261203165157/https://spec.openapis.org/oas/v3.1.0) |
| PEP 8 | Style Guide for Python Code | As of 2026-12-08 | Living (rarely changes) | [2026-12-03](https://web.archive.org/web/20261203035355/https://peps.python.org/pep-0008/) |
| PEP 257 | Docstring Conventions | As of 2026-12-08 | Living (rarely changes) | [2026-12-01](https://web.archive.org/web/20261201222531/https://peps.python.org/pep-0257/) |
| Google style | Google Python Style Guide §3.8 Comments and Docstrings | As of 2026-12-08 | Living | [2026-12-01](https://web.archive.org/web/20261201222535/https://google.github.io/styleguide/pyguide.html) |
| FA-big | FastAPI docs: Bigger Applications | As of 2026-12-08 | Living | [2026-12-03](https://web.archive.org/web/20261203151940/https://fastapi.tiangolo.com/tutorial/bigger-applications/) |
| 12F | The Twelve-Factor App: III. Config | As of 2026-12-08 | Living (rarely changes) | [2026-12-06](https://web.archive.org/web/20261206080935/https://12factor.net/config) |
| SemVer | Semantic Versioning | 2.0.0 | Versioned | [2026-12-06](https://web.archive.org/web/20261206095025/https://semver.org/) |
| CC | Conventional Commits | 1.0.0 | Versioned | [2026-12-05](https://web.archive.org/web/20261205184803/https://www.conventionalcommits.org/en/v1.0.0/) |
| Postman best practices | REST API design practices shipped with the Postman CLI skills | Copy in this repo | Local file | — |

When a living source changes in a way that matters, update the rule here, its "Version
cited" date, and the pinned commit or archived copy.

<!-- Link targets for the [tags] used in the tables above. Invisible when rendered. -->
[RFC 2119]: https://www.rfc-editor.org/rfc/rfc2119
[RFC 8174]: https://www.rfc-editor.org/rfc/rfc8174
[RFC 9110]: https://www.rfc-editor.org/rfc/rfc9110
[RFC 7396]: https://www.rfc-editor.org/rfc/rfc7396
[RFC 3339]: https://www.rfc-editor.org/rfc/rfc3339
[RFC 9457]: https://www.rfc-editor.org/rfc/rfc9457
[RFC 9562]: https://www.rfc-editor.org/rfc/rfc9562
[RFC 8594]: https://www.rfc-editor.org/rfc/rfc8594
[RFC 9745]: https://www.rfc-editor.org/rfc/rfc9745
[Z]: https://opensource.zalando.com/restful-api-guidelines/
[AIP-121]: https://google.aip.dev/121
[AIP-136]: https://google.aip.dev/136
[AIP-158]: https://google.aip.dev/158
[AIP-185]: https://google.aip.dev/185
[OWASP]: https://owasp.org/API-Security/editions/2023/en/0x11-t10/
[OAS]: https://spec.openapis.org/oas/v3.1.0
[PEP 8]: https://peps.python.org/pep-0008/
[PEP 257]: https://peps.python.org/pep-0257/
[Google style]: https://google.github.io/styleguide/pyguide.html#38-comments-and-docstrings
[FA-big]: https://fastapi.tiangolo.com/tutorial/bigger-applications/
[12F]: https://12factor.net/config
[SemVer]: https://semver.org/
[CC]: https://www.conventionalcommits.org/en/v1.0.0/
[Postman best practices]: ../postman/skills/api-documentation/reference/rest-api-best-practices.md
