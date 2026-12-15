"""Persist signed air-gap source manifests and verification metadata."""
from alembic import op

revision = "20261214_0017"
down_revision = "20261214_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS airgap_source_manifests (
            bundle_id INTEGER PRIMARY KEY REFERENCES evidence_bundles(id) ON DELETE CASCADE,
            record TEXT NOT NULL
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS airgap_source_manifests")
