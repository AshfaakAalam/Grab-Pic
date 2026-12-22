"""Store one expiring password reset digest per user."""
from alembic import op
import sqlalchemy as sa

revision = "bfc5aa4e9298"
down_revision = "a90461b82ced"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("reset_token_hash", sa.String(64), nullable=True))
    op.add_column("users", sa.Column("reset_requested_at", sa.DateTime(timezone=True), nullable=True))
    op.create_unique_constraint("uq_users_reset_token_hash", "users", ["reset_token_hash"])


def downgrade():
    op.drop_constraint("uq_users_reset_token_hash", "users", type_="unique")
    op.drop_column("users", "reset_requested_at")
    op.drop_column("users", "reset_token_hash")
