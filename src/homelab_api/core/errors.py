"""Problem Details error responses (RFC 9457) for the whole API.

Services raise ``ApiError`` subclasses; the handlers registered by
``register_error_handlers`` turn every error, including framework ones such as
unknown routes and validation failures, into ``application/problem+json``.
See ERR-01 to ERR-05 in docs/api-conventions.md.
"""

import logging
import re
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

PROBLEM_MEDIA_TYPE = "application/problem+json"
PROBLEM_BASE_URI = "https://homelab.local/problems/"


class FieldError(BaseModel):
    """One invalid field in a request."""

    field: str = Field(
        description="Dotted path to the field. Body fields have no prefix; query and path "
        "parameters start with `query.` / `path.`.",
        examples=["items.0.quantity", "query.limit"],
    )
    message: str = Field(examples=["Input should be greater than 0"])


class Problem(BaseModel):
    """RFC 9457 problem details body, with this API's extension members."""

    type: str = Field(examples=[PROBLEM_BASE_URI + "not-found"])
    title: str = Field(examples=["Not Found"])
    status: int = Field(examples=[404])
    detail: str | None = Field(default=None, examples=["Session not found."])
    instance: str | None = Field(
        default=None, examples=["/api/v1/sessions/0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f"]
    )
    code: str = Field(description="Stable machine-readable error code.", examples=["NOT_FOUND"])
    request_id: str | None = Field(default=None, description="Value of the X-Request-ID header.")
    errors: list[FieldError] | None = Field(
        default=None, description="All validation problems, present on 422 responses."
    )


class ApiError(Exception):
    """Base class for errors raised by services; rendered as problem+json.

    Subclasses set ``status`` and ``code``; callers pass a human-readable detail.
    """

    status: int = HTTPStatus.INTERNAL_SERVER_ERROR
    code: str = "INTERNAL_ERROR"

    def __init__(
        self,
        detail: str | None = None,
        *,
        code: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Create the error.

        Args:
            detail: Human-readable explanation for this occurrence.
            code: Overrides the class's default machine-readable code.
            headers: Extra response headers, e.g. ``Retry-After``.
        """
        super().__init__(detail or "")
        self.detail = detail
        self.headers = headers
        if code:
            self.code = code


class BadRequestError(ApiError):
    """The request is malformed in a way validation can't express."""

    status = HTTPStatus.BAD_REQUEST
    code = "BAD_REQUEST"


class UnauthorizedError(ApiError):
    """No credentials, or invalid ones (401). Sends ``WWW-Authenticate: Bearer``."""

    status = HTTPStatus.UNAUTHORIZED
    code = "UNAUTHORIZED"

    def __init__(self, detail: str | None = None, *, code: str | None = None) -> None:
        """Create the error.

        Args:
            detail: Human-readable explanation for this occurrence.
            code: Overrides the class's default machine-readable code.
        """
        super().__init__(detail, code=code, headers={"WWW-Authenticate": "Bearer"})


class ForbiddenError(ApiError):
    """The caller's role may not perform this action."""

    status = HTTPStatus.FORBIDDEN
    code = "FORBIDDEN"


class NotFoundError(ApiError):
    """The resource doesn't exist, or the caller may not see it (SEC-02)."""

    status = HTTPStatus.NOT_FOUND
    code = "NOT_FOUND"


class ConflictError(ApiError):
    """The request conflicts with the resource's current state."""

    status = HTTPStatus.CONFLICT
    code = "CONFLICT"


class ContentTooLargeError(ApiError):
    """An upload is bigger than the server accepts (413)."""

    status = HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    code = "CONTENT_TOO_LARGE"


class UnsupportedMediaTypeError(ApiError):
    """An upload's actual content isn't a type this endpoint accepts (415)."""

    status = HTTPStatus.UNSUPPORTED_MEDIA_TYPE
    code = "UNSUPPORTED_MEDIA_TYPE"


class TooManyRequestsError(ApiError):
    """Rate limit hit (429, SEC-06). Sends ``Retry-After``."""

    status = HTTPStatus.TOO_MANY_REQUESTS
    code = "TOO_MANY_REQUESTS"

    def __init__(self, retry_after_seconds: int, detail: str | None = None) -> None:
        """Create the error.

        Args:
            retry_after_seconds: When the client may try again.
            detail: Human-readable explanation for this occurrence.
        """
        super().__init__(detail, headers={"Retry-After": str(retry_after_seconds)})


class ServiceUnavailableError(ApiError):
    """A dependency the request needs is down (503)."""

    status = HTTPStatus.SERVICE_UNAVAILABLE
    code = "SERVICE_UNAVAILABLE"


def _slug(status: int) -> str:
    return HTTPStatus(status).phrase.lower().replace(" ", "-")


def problem_response(
    request: Request,
    status: int,
    *,
    code: str,
    detail: str | None = None,
    errors: list[FieldError] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build a problem+json response.

    Args:
        request: The current request, used for ``instance`` and the request ID.
        status: HTTP status code.
        code: Stable machine-readable error code.
        detail: Human-readable explanation.
        errors: Field-level validation problems.
        headers: Extra response headers (for example ``Retry-After``).

    Returns:
        The JSON response with media type ``application/problem+json``.
    """
    problem = Problem(
        type=PROBLEM_BASE_URI + _slug(status),
        title=HTTPStatus(status).phrase,
        status=status,
        detail=detail,
        instance=request.url.path,
        code=code,
        request_id=getattr(request.state, "request_id", None),
        errors=errors,
    )
    return JSONResponse(
        problem.model_dump(exclude_none=True),
        status_code=status,
        media_type=PROBLEM_MEDIA_TYPE,
        headers=headers,
    )


async def _api_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return problem_response(
        request, exc.status, code=exc.code, detail=exc.detail, headers=exc.headers
    )


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code = _slug(exc.status_code).replace("-", "_").upper()
    detail = exc.detail if isinstance(exc.detail, str) else None
    return problem_response(request, exc.status_code, code=code, detail=detail, headers=exc.headers)


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = []
    for err in exc.errors():
        loc = list(err["loc"])
        if loc and loc[0] == "body":  # body fields are reported without a prefix
            loc = loc[1:]
        errors.append(FieldError(field=".".join(str(p) for p in loc) or "body", message=err["msg"]))
    return problem_response(
        request,
        HTTPStatus.UNPROCESSABLE_CONTENT,
        code="VALIDATION_FAILED",
        detail="The request has invalid fields.",
        errors=errors,
    )


async def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    # Log everything server-side; the client only gets the request ID (ERR-04).
    logger.exception("Unhandled error", exc_info=exc)
    return problem_response(
        request,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        code="INTERNAL_ERROR",
        detail="An unexpected error occurred.",
        # Runs outside the request-ID middleware, so add the header here (OBS-01).
        headers={"X-Request-ID": getattr(request.state, "request_id", "")},
    )


def register_error_handlers(app: FastAPI) -> None:
    """Install the problem+json handlers on the app.

    Args:
        app: The FastAPI application.
    """
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unexpected_error)


# A request ID as the middleware generates it, for documentation examples.
_EXAMPLE_REQUEST_ID = "4f1c2a9e8b7d4e6f9a0b1c2d3e4f5a6b"
# Stands in for path parameters, so ``instance`` looks like a real request path.
_EXAMPLE_ID = "0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f"
# The value the 422 example sends for an invalid path parameter.
_INVALID_PATH_VALUE = "abc"

_HEADER_DOCS: dict[str, dict[str, Any]] = {
    "Retry-After": {
        "description": "Seconds to wait before trying again.",
        "schema": {"type": "integer"},
    },
    "WWW-Authenticate": {
        "description": "Always `Bearer`: send a session token.",
        "schema": {"type": "string"},
    },
}


def _problem_example(
    status: int, code: str, detail: str | None, errors: list[FieldError] | None = None
) -> dict[str, Any]:
    """Build an example body exactly as ``problem_response`` would send it.

    ``instance`` is left empty here and filled with the route's path by
    ``install_problem_openapi``, which knows the path.
    """
    return Problem(
        type=PROBLEM_BASE_URI + _slug(status),
        title=HTTPStatus(status).phrase,
        status=status,
        detail=detail,
        instance="",
        code=code,
        request_id=_EXAMPLE_REQUEST_ID,
        errors=errors,
    ).model_dump(exclude_none=True)


def _named_examples(bodies: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Key OpenAPI ``examples`` by error code, numbering codes that repeat."""
    named: dict[str, dict[str, Any]] = {}
    for body in bodies:
        name, n = body["code"], 2
        while name in named:
            name, n = f"{body['code']}_{n}", n + 1
        named[name] = {"summary": body.get("detail") or body["code"], "value": body}
    return named


def problem_responses(*errors: ApiError) -> dict[int | str, dict[str, Any]]:
    """Document a route's error responses in OpenAPI (HTTP-05, DOC-07).

    Pass every error the route can return, built exactly as the code raises it, so
    ``/docs`` shows each one's real status, ``code`` and ``detail``. Several errors with
    the same status become separate named examples of that status::

        responses=problem_responses(
            *AUTH_ERRORS,  # the 401s every protected route can return
            NotFoundError("Session not found."),
        )

    Args:
        *errors: The ``ApiError`` instances the route can return.

    Returns:
        A mapping suitable for the route decorator's ``responses`` argument.
    """
    by_status: dict[int, list[ApiError]] = {}
    for error in errors:
        by_status.setdefault(int(error.status), []).append(error)

    responses: dict[int | str, dict[str, Any]] = {}
    for status, group in sorted(by_status.items()):
        bodies = [_problem_example(status, e.code, e.detail) for e in group]
        response: dict[str, Any] = {
            "description": HTTPStatus(status).phrase,
            "content": {PROBLEM_MEDIA_TYPE: {"examples": _named_examples(bodies)}},
        }
        header_names = {name for e in group for name in (e.headers or {})}
        if header_names:
            response["headers"] = {
                name: _HEADER_DOCS.get(name, {"schema": {"type": "string"}})
                for name in sorted(header_names)
            }
        responses[status] = response
    return responses


def _param_failure(param: dict[str, Any]) -> str | None:
    """The message pydantic gives for a bad value of ``param``, or None if none can fail.

    Looks inside ``anyOf`` so ``uuid.UUID | None`` and ``int | None`` count. An optional
    plain string can't fail validation, so it gets no example.
    """
    schema = param.get("schema", {})
    variants = [schema, *schema.get("anyOf", [])]
    if any(v.get("format") == "uuid" for v in variants):
        return "Input should be a valid UUID, invalid length: found 3"
    if any(v.get("type") == "integer" for v in variants):
        return "Input should be a valid integer, unable to parse string as an integer"
    if param.get("required"):
        return "Field required"
    return None


def _validation_example(
    operation: dict[str, Any], schemas: dict[str, Any], path: str
) -> tuple[dict[str, Any], str] | None:
    """Build a 422 example for a real input of the operation, and its ``instance``.

    With a JSON or multipart body, every required field is reported missing (the API reports all
    problems at once, ERR-03). Without one, the first parameter that can fail gets an
    invalid value and the message pydantic really produces for it. Returns None if no
    input can fail validation, so the route has no 422 to document.
    """
    instance = re.sub(r"\{[^}]+\}", _EXAMPLE_ID, path)
    content = operation.get("requestBody", {}).get("content", {})
    media = content.get("application/json") or content.get("multipart/form-data") or {}
    body_ref = media.get("schema", {}).get("$ref", "")
    required = schemas.get(body_ref.rsplit("/", 1)[-1], {}).get("required", [])
    field_errors = [FieldError(field=name, message="Field required") for name in required]
    if not field_errors:
        for param in operation.get("parameters", []):
            message = _param_failure(param)
            if message is None:
                continue
            field_errors = [FieldError(field=f"{param['in']}.{param['name']}", message=message)]
            if param["in"] == "path":
                instance = re.sub(
                    r"\{[^}]+\}",
                    _EXAMPLE_ID,
                    path.replace("{" + param["name"] + "}", _INVALID_PATH_VALUE),
                )
            break
    if not field_errors and not body_ref:
        return None
    body = _problem_example(
        HTTPStatus.UNPROCESSABLE_CONTENT,
        "VALIDATION_FAILED",
        "The request has invalid fields.",
        field_errors or None,
    )
    return body, instance


def _is_problem_response(response: dict[str, Any]) -> bool:
    """True for responses declared by ``problem_responses`` or FastAPI's automatic 422.

    Error responses with their own body (the health check's 503) are left alone.
    """
    content = response.get("content", {})
    if PROBLEM_MEDIA_TYPE in content:
        return True
    schema_ref = content.get("application/json", {}).get("schema", {}).get("$ref", "")
    return schema_ref.endswith("/HTTPValidationError")


def install_problem_openapi(app: FastAPI) -> None:
    """Make the OpenAPI spec describe errors exactly as the handlers send them.

    FastAPI documents error models under ``application/json`` and adds its own
    ``HTTPValidationError`` 422 to every operation that takes input. This rewrites
    every 4xx/5xx response, including that automatic 422, to
    ``application/problem+json`` with the ``Problem`` schema, and gives each one an
    example of its own status, code and detail with the route's path as ``instance``
    (HTTP-05, DOC-05, DOC-07).

    Args:
        app: The FastAPI application.
    """

    def openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        spec = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
        )
        schemas = spec.setdefault("components", {}).setdefault("schemas", {})
        problem_schema = Problem.model_json_schema(ref_template="#/components/schemas/{model}")
        schemas.update(problem_schema.pop("$defs", {}))
        schemas["Problem"] = problem_schema
        ref = {"$ref": "#/components/schemas/Problem"}

        for path, path_item in spec.get("paths", {}).items():
            instance = re.sub(r"\{[^}]+\}", _EXAMPLE_ID, path)
            for method, operation in path_item.items():
                responses = operation.get("responses", {})
                for status, response in list(responses.items()):
                    is_error = status.isdigit() and status[0] in "45"
                    if not (is_error and _is_problem_response(response)):
                        continue
                    media = response.get("content", {}).get(PROBLEM_MEDIA_TYPE, {})
                    examples = media.get("examples")
                    if examples:
                        for item in examples.values():
                            item["value"] = {**item["value"], "instance": instance}
                    elif status == "422":
                        built = _validation_example(operation, schemas, path)
                        if built is None:  # nothing can fail validation: no 422 to show
                            del responses[status]
                            continue
                        body, body_instance = built
                        examples = _named_examples([{**body, "instance": body_instance}])
                    else:
                        # DOC-07: no invented examples; problem_responses() supplies real ones.
                        raise RuntimeError(
                            f"{method.upper()} {path} documents a {status} without examples; "
                            "declare it with problem_responses(...)."
                        )
                    response["content"] = {
                        PROBLEM_MEDIA_TYPE: {"schema": ref, "examples": examples}
                    }

        for unused in ("HTTPValidationError", "ValidationError"):
            schemas.pop(unused, None)
        app.openapi_schema = spec
        return spec

    app.openapi = openapi  # type: ignore[method-assign]
