"""audit events: security log per family

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-21 19:27:28.591579

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "audit_events",
        sa.Column("family_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("subject_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "type",
            sa.Enum(
                "LOGIN_SUCCEEDED",
                "LOGIN_FAILED",
                "LOGIN_RATE_LIMITED",
                "SIGNED_OUT",
                "SESSION_REVOKED",
                "ALL_SESSIONS_REVOKED",
                "PASSWORD_CHANGED",
                "PASSWORD_RESET",
                "MEMBER_CREATED",
                "MEMBER_UPDATED",
                "MEMBER_DEACTIVATED",
                "MEMBER_REACTIVATED",
                "AVATAR_CHANGED",
                name="auditeventtype",
                native_enum=False,
                length=40,
            ),
            nullable=False,
        ),
        sa.Column("ip", sa.String(length=45), nullable=True),
        sa.Column("user_agent", sa.String(length=255), nullable=True),
        sa.Column(
            "details", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False
        ),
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
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_audit_events_actor_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["family_id"],
            ["families.id"],
            name=op.f("fk_audit_events_family_id_families"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["subject_user_id"],
            ["users.id"],
            name=op.f("fk_audit_events_subject_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_events")),
    )
    op.create_index(op.f("ix_audit_events_actor_id"), "audit_events", ["actor_id"], unique=False)
    op.create_index(
        "ix_audit_events_family_id_id", "audit_events", ["family_id", "id"], unique=False
    )
    op.create_index(
        op.f("ix_audit_events_subject_user_id"), "audit_events", ["subject_user_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_audit_events_subject_user_id"), table_name="audit_events")
    op.drop_index("ix_audit_events_family_id_id", table_name="audit_events")
    op.drop_index(op.f("ix_audit_events_actor_id"), table_name="audit_events")
    op.drop_table("audit_events")
