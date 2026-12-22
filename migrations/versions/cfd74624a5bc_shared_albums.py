"""Track who uploaded each photo and retain cleanup work across failures."""
import sqlalchemy as sa
from alembic import op

revision = "cfd74624a5bc"
down_revision = "bfc5aa4e9298"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("photos", sa.Column("uploaded_by_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_photos_uploaded_by_id_users", "photos", "users",
                          ["uploaded_by_id"], ["id"], ondelete="SET NULL")
    # Only event owners could upload before this migration.
    op.execute("UPDATE photos SET uploaded_by_id = events.user_id FROM events "
               "WHERE photos.event_id = events.id")
    op.create_table(
        "photo_cleanup",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("storage_keys", sa.JSON(), nullable=False),
        sa.Column("face_ids", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("photo_cleanup")
    op.drop_constraint("fk_photos_uploaded_by_id_users", "photos", type_="foreignkey")
    op.drop_column("photos", "uploaded_by_id")
