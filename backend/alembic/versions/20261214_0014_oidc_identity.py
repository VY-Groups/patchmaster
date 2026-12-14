"""Bind OIDC accounts to immutable provider identities.

Revision ID: 20261214_0014
Revises: 20261028_0013

Existing accounts deliberately remain unbound. No email-based backfill.
"""
from alembic import op

revision = "20261214_0014"
down_revision = "20261028_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS oidc_identity VARCHAR(64)")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_oidc_identity ON users (oidc_identity)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ux_users_oidc_identity")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS oidc_identity")
