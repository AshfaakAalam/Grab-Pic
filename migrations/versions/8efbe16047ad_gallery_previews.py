"""Record the byte count of a published WebP. NULL keeps older photos readable."""
from alembic import op
import sqlalchemy as sa

revision = "8efbe16047ad"
down_revision = "e9e8f16b2d37"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("photos", sa.Column("preview_size", sa.BigInteger(), nullable=True))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM photos WHERE preview_size IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Remove generated previews and clear their sizes before dropping the column.")
    op.drop_column("photos", "preview_size")
