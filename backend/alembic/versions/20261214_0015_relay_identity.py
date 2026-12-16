"""Durable relay identity and artifact storage."""
from alembic import op
from database import Base

revision = "20261214_0015"
down_revision = "20261214_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from models.db_models.relay import RelayArtifact
    op.execute("ALTER TABLE relays ADD COLUMN IF NOT EXISTS tenant_id INTEGER")
    op.execute("ALTER TABLE relays ADD COLUMN IF NOT EXISTS token_digest VARCHAR(64)")
    op.execute("ALTER TABLE relays ADD COLUMN IF NOT EXISTS token_expires_at TIMESTAMP")
    Base.metadata.create_all(bind=op.get_bind(), tables=[RelayArtifact.__table__], checkfirst=True)


def downgrade() -> None:
    op.drop_table("relay_artifacts")
    op.execute("ALTER TABLE relays DROP COLUMN IF EXISTS token_expires_at")
    op.execute("ALTER TABLE relays DROP COLUMN IF EXISTS token_digest")
    op.execute("ALTER TABLE relays DROP COLUMN IF EXISTS tenant_id")
