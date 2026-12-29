"""Track direct upload authorizations. Existing photo keys stay local until verified."""
from alembic import op
import sqlalchemy as sa

revision = "e9e8f16b2d37"
down_revision = "cfd74624a5bc"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "pending_uploads",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("bucket", sa.String(63), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, index=True),
    )


def downgrade():
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM photos WHERE storage_key LIKE 'r2://%' LIMIT 1")).first():
        raise RuntimeError("Restore remote photos locally before downgrading the app.")
    if bind.execute(sa.text("SELECT 1 FROM pending_uploads LIMIT 1")).first():
        raise RuntimeError("Finish or expire pending uploads before downgrading.")
    op.drop_table("pending_uploads")
