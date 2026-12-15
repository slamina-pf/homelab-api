---
name: new-endpoint
description: Add or change a single endpoint in an existing homelab-api module, contract first, following docs/api-conventions.md and the Postman api-engineer workflow. Use for "add an endpoint", "change the response of", "add a filter to", "add a custom action like :close".
---

# New or changed endpoint

Rule IDs refer to `docs/api-conventions.md`. Also follow `postman/skills/api-engineer/SKILL.md`.

1. **Contract first.** State method, path, request schema, response schema, status codes, who may call it, side effects. If it changes an existing endpoint, classify the change with VER-01 / VER-02: additive is fine, breaking needs `/api/v2` and the user's approval.
2. **Schemas** in the module's `schemas.py` (BODY-*, DOC-03).
3. **Service function** in `service.py`: family/visibility filter on every query (SEC-02), business errors as `ApiError` subclasses (ERR-05), calls to other modules through their services (CODE-04).
4. **Route** in `router.py`: thin (CODE-02); `summary`, docstring, `status_code`, `responses=problem_responses(...)` with every error the route can return, built as it is raised (`*AUTH_ERRORS`, `forbidden_error()`, `NotFoundError("Shopping list not found.")`), so `/docs` shows each one as a real example (DOC-02, HTTP-05, DOC-07). Create → 201 + `Location`. Delete → 204. List → `PageQuery` + `paginate` (PAGE-*). Custom action → `POST /resources/{id}:action` (URL-06).
5. **Migration** if models changed (DB-02).
6. **pytest** covering success, 422, 404, forbidden role and other family (TEST-01, TEST-02).
7. **Postman request** with assertions in the module's folder (TEST-03); lint the collection.
8. **Run** ruff, pytest and the Postman collection; then the `api-reviewer` subagent.
9. **Report** what changed in the contract, which checks ran and their results.
