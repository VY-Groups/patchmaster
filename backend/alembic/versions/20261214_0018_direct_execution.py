"""Durable controller admission for direct signed patch operations."""
from alembic import op

revision = "20261214_0018"
down_revision = "20261214_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS direct_executions (
            execution_id VARCHAR(32) PRIMARY KEY,
            host_id INTEGER NOT NULL,
            agent_id VARCHAR(100) NOT NULL,
            tenant_id INTEGER,
            requester_id INTEGER NOT NULL,
            payload_sha256 VARCHAR(64) NOT NULL,
            created_at TIMESTAMP NOT NULL
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS direct_executions")
