"""Durable independent rollout execution evidence."""
from alembic import op

revision = "20261216_0019"
down_revision = "20261214_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS rollout_execution_attestations (
            job_id INTEGER PRIMARY KEY REFERENCES patch_jobs(id) ON DELETE CASCADE,
            record TEXT NOT NULL
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS rollout_execution_attestations")
