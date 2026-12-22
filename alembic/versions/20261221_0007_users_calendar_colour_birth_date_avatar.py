"""users: calendar colour, birth date, avatar

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-21 19:53:45.714252

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Copied, not imported: a migration must keep doing what it did when it was written.
_PALETTE = (
    "#4F7CAC",
    "#C2185B",
    "#2E7D32",
    "#EF6C00",
    "#6A1B9A",
    "#00838F",
    "#AD1457",
    "#558B2F",
    "#5D4037",
    "#3949AB",
)


def upgrade() -> None:
    # Nullable first, then each existing member gets the palette colour for their
    # position in the family (oldest first), then NOT NULL.
    op.add_column("users", sa.Column("calendar_color", sa.String(length=7), nullable=True))
    palette = "ARRAY[" + ", ".join(f"'{c}'" for c in _PALETTE) + "]"
    op.execute(
        f"""
        UPDATE users SET calendar_color = ranked.color
        FROM (
            SELECT id, ({palette})[
                ((row_number() OVER (PARTITION BY family_id ORDER BY id) - 1) % {len(_PALETTE)}) + 1
            ] AS color
            FROM users
        ) AS ranked
        WHERE users.id = ranked.id
        """
    )
    op.alter_column("users", "calendar_color", nullable=False)
    op.add_column("users", sa.Column("birth_date", sa.Date(), nullable=True))
    op.add_column("users", sa.Column("avatar_file_id", sa.Uuid(), nullable=True))
    op.create_index(op.f("ix_users_avatar_file_id"), "users", ["avatar_file_id"], unique=False)
    op.create_foreign_key(
        op.f("fk_users_avatar_file_id_files"),
        "users",
        "files",
        ["avatar_file_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("fk_users_avatar_file_id_files"), "users", type_="foreignkey")
    op.drop_index(op.f("ix_users_avatar_file_id"), table_name="users")
    op.drop_column("users", "avatar_file_id")
    op.drop_column("users", "birth_date")
    op.drop_column("users", "calendar_color")
