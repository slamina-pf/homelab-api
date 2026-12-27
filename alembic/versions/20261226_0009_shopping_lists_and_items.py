"""shopping lists and items

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-26 20:33:32.467713

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "shopping_lists",
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("family_id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column(
            "visibility",
            sa.Enum(
                "FAMILY",
                "PRIVATE",
                "SHARED",
                name="visibility",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["family_id"],
            ["families.id"],
            name=op.f("fk_shopping_lists_family_id_families"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_shopping_lists_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shopping_lists")),
    )
    op.create_index(
        op.f("ix_shopping_lists_family_id"), "shopping_lists", ["family_id"], unique=False
    )
    op.create_index(
        op.f("ix_shopping_lists_owner_id"), "shopping_lists", ["owner_id"], unique=False
    )
    op.create_table(
        "shopping_items",
        sa.Column("family_id", sa.Uuid(), nullable=False),
        sa.Column("list_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("quantity", sa.String(length=30), nullable=True),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column(
            "category",
            sa.Enum(
                "PRODUCE",
                "MEAT",
                "DAIRY",
                "BAKERY",
                "PANTRY",
                "FROZEN",
                "DRINKS",
                "CLEANING",
                "PERSONAL_CARE",
                "PHARMACY",
                "HOUSEHOLD",
                "OTHER",
                name="itemcategory",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("added_by_id", sa.Uuid(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checked_by_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["added_by_id"],
            ["users.id"],
            name=op.f("fk_shopping_items_added_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["checked_by_id"],
            ["users.id"],
            name=op.f("fk_shopping_items_checked_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["family_id"],
            ["families.id"],
            name=op.f("fk_shopping_items_family_id_families"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["list_id"],
            ["shopping_lists.id"],
            name=op.f("fk_shopping_items_list_id_shopping_lists"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shopping_items")),
    )
    op.create_index(
        op.f("ix_shopping_items_added_by_id"), "shopping_items", ["added_by_id"], unique=False
    )
    op.create_index(
        op.f("ix_shopping_items_checked_by_id"), "shopping_items", ["checked_by_id"], unique=False
    )
    op.create_index(
        op.f("ix_shopping_items_family_id"), "shopping_items", ["family_id"], unique=False
    )
    op.create_index(op.f("ix_shopping_items_list_id"), "shopping_items", ["list_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_shopping_items_list_id"), table_name="shopping_items")
    op.drop_index(op.f("ix_shopping_items_family_id"), table_name="shopping_items")
    op.drop_index(op.f("ix_shopping_items_checked_by_id"), table_name="shopping_items")
    op.drop_index(op.f("ix_shopping_items_added_by_id"), table_name="shopping_items")
    op.drop_table("shopping_items")
    op.drop_index(op.f("ix_shopping_lists_owner_id"), table_name="shopping_lists")
    op.drop_index(op.f("ix_shopping_lists_family_id"), table_name="shopping_lists")
    op.drop_table("shopping_lists")
