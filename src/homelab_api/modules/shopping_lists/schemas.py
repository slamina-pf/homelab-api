"""Request and response bodies for shopping lists and their items (BODY-03)."""

import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from homelab_api.core.text import NO_NUL
from homelab_api.core.visibility import Visibility
from homelab_api.modules.shopping_lists.models import ItemCategory

_LIST_ID = "0193b5c4-7e2a-7c3d-9f10-000000000010"
_ITEM_ID = "0193b5c4-7e2a-7c3d-9f10-000000000020"
_MAMA = "0193b5c4-7e2a-7c3d-9f10-000000000002"
_SOFIA = "0193b5c4-7e2a-7c3d-9f10-000000000003"

ListName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=80),
    NO_NUL,
    Field(description="Name of the list.", examples=["Súper"]),
]
ItemName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=120),
    NO_NUL,
    Field(description="What to buy.", examples=["Leche"]),
]


def _blank_is_none(value: str | None) -> str | None:
    return value or None


Quantity = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, max_length=30), NO_NUL] | None,
    AfterValidator(_blank_is_none),
    Field(description="How much, as free text. `null` clears it.", examples=["2 L"]),
]
Note = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, max_length=200), NO_NUL] | None,
    AfterValidator(_blank_is_none),
    Field(description="Anything else to know. `null` clears it.", examples=["La deslactosada"]),
]
SharedWith = Annotated[
    list[uuid.UUID],
    Field(
        max_length=100,
        description="Members who see a `SHARED` list besides its owner. They can add, check "
        "and remove items, but not rename, share or delete the list.",
        examples=[[_SOFIA]],
    ),
]


def _hide_default(schema: dict) -> None:
    schema.pop("default", None)


def _check_shares(visibility: Visibility, shared_with: list[uuid.UUID] | None) -> None:
    if shared_with and visibility != Visibility.SHARED:
        raise ValueError("shared_with needs visibility SHARED")


class ShoppingListCreate(BaseModel):
    """A new list, owned by the caller."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [{"name": "Súper", "visibility": "SHARED", "shared_with": [_SOFIA]}]
        },
    )

    name: ListName
    visibility: Visibility = Field(
        default=Visibility.FAMILY,
        description="`FAMILY`: everyone except GUESTs. `PRIVATE`: only the owner. `SHARED`: "
        "the owner and `shared_with`.",
    )
    shared_with: SharedWith = Field(default_factory=list)

    @model_validator(mode="after")
    def _shares_match_visibility(self) -> Self:
        _check_shares(self.visibility, self.shared_with)
        return self


class ShoppingListUpdate(BaseModel):
    """Changes to a list (JSON Merge Patch, HTTP-03). None of the fields can be `null`."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"name": "Mercado"}]})

    # Typed without None so an explicit null is a 422; absent fields are dropped with
    # model_dump(exclude_unset=True).
    name: ListName = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
    )
    visibility: Visibility = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
        description="Owner only. Leaving `SHARED` forgets who it was shared with.",
        examples=["FAMILY"],
    )
    shared_with: SharedWith = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
    )

    @model_validator(mode="after")
    def _shares_match_visibility(self) -> Self:
        # Without `visibility`, the service checks against the saved list (409).
        if "visibility" in self.model_fields_set:
            _check_shares(self.visibility, self.shared_with)
        return self


class ShoppingListOut(BaseModel):
    """A shopping list, without its items."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": _LIST_ID,
                    "name": "Súper",
                    "owner_id": _MAMA,
                    "visibility": "SHARED",
                    "shared_with": [_SOFIA],
                    "open_items": 5,
                    "checked_items": 2,
                    "created_at": "2026-12-26T15:04:05Z",
                    "updated_at": "2026-12-26T15:04:05Z",
                }
            ]
        },
    )

    id: uuid.UUID
    name: str
    owner_id: uuid.UUID = Field(description="Who created it.")
    visibility: Visibility
    shared_with: list[uuid.UUID] = Field(description="Empty unless `visibility` is `SHARED`.")
    open_items: int = Field(description="Items still to buy.")
    checked_items: int = Field(description="Items already checked off.")
    created_at: datetime
    updated_at: datetime = Field(
        description="When the list itself last changed; its items don't count."
    )


class ShoppingItemCreate(BaseModel):
    """Something to buy."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "name": "Leche",
                    "quantity": "2 L",
                    "note": "La deslactosada",
                    "category": "DAIRY",
                }
            ]
        },
    )

    name: ItemName
    quantity: Quantity = None
    note: Note = None
    category: ItemCategory = Field(default=ItemCategory.OTHER, description="Aisle of the store.")


class ShoppingItemUpdate(BaseModel):
    """Changes to an item (JSON Merge Patch, HTTP-03)."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"checked": True}]})

    name: ItemName = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
    )
    quantity: Quantity = None
    note: Note = None
    category: ItemCategory = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
        description="Aisle of the store.",
        examples=["DAIRY"],
    )
    checked: bool = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
        description="True when it's in the cart, false to put it back on the list.",
        examples=[True],
    )


class ShoppingItemOut(BaseModel):
    """An item on a shopping list."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": _ITEM_ID,
                    "list_id": _LIST_ID,
                    "name": "Leche",
                    "quantity": "2 L",
                    "note": "La deslactosada",
                    "category": "DAIRY",
                    "checked": True,
                    "checked_at": "2026-12-26T18:30:00Z",
                    "checked_by_id": _SOFIA,
                    "added_by_id": _MAMA,
                    "created_at": "2026-12-26T15:04:05Z",
                    "updated_at": "2026-12-26T18:30:00Z",
                }
            ]
        },
    )

    id: uuid.UUID
    list_id: uuid.UUID
    name: str
    quantity: str | None = None
    note: str | None = None
    category: ItemCategory = Field(description="Clients must tolerate categories added later.")
    checked: bool
    checked_at: datetime | None = Field(default=None, description="Null while unchecked.")
    checked_by_id: uuid.UUID | None = Field(default=None, description="Who checked it off.")
    added_by_id: uuid.UUID | None = Field(default=None, description="Who added it.")
    created_at: datetime
    updated_at: datetime
