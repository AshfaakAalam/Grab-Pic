"""Add password credentials, login sessions and event invitations."""
from alembic import op
import sqlalchemy as sa

revision = "a90461b82ced"
down_revision = "383807d956ef"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("password_hash", sa.String(255), nullable=True))
    op.create_table("event_members",
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("events.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    )
    for table, column, target in [
        ("login_sessions", "user_id", "users.id"),
        ("event_invites", "event_id", "events.id"),
    ]:
        op.create_table(table,
            sa.Column("token_hash", sa.String(64), primary_key=True),
            sa.Column(column, sa.Integer(), sa.ForeignKey(target, ondelete="CASCADE"), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(f"ix_{table}_expires_at", table, ["expires_at"])


def downgrade():
    op.drop_table("event_invites")
    op.drop_table("login_sessions")
    op.drop_table("event_members")
    op.drop_column("users", "password_hash")
