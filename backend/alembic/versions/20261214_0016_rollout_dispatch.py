"""Durable rollout dispatch claims; legacy records remain unqueued."""
from alembic import op

revision = "20261214_0016"
down_revision = "20261214_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE ring_rollout_runs ADD COLUMN IF NOT EXISTS dispatch_state VARCHAR(24)")
    op.execute("ALTER TABLE ring_rollout_runs ADD COLUMN IF NOT EXISTS dispatch_claimed_at TIMESTAMP")
    op.execute("ALTER TABLE ring_rollout_runs ADD COLUMN IF NOT EXISTS dispatch_finished_at TIMESTAMP")
    op.execute("CREATE INDEX IF NOT EXISTS ix_ring_rollout_runs_dispatch_state ON ring_rollout_runs (dispatch_state)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_ring_rollout_runs_dispatch_state")
    op.execute("ALTER TABLE ring_rollout_runs DROP COLUMN IF EXISTS dispatch_finished_at")
    op.execute("ALTER TABLE ring_rollout_runs DROP COLUMN IF EXISTS dispatch_claimed_at")
    op.execute("ALTER TABLE ring_rollout_runs DROP COLUMN IF EXISTS dispatch_state")
