"""Add llm_rules table."""
from alembic import op
import sqlalchemy as sa

revision = "0002_llm_rules"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "llm_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("category", sa.String(32), nullable=False, server_default="general"),
        sa.Column("applies_to", sa.String(16), nullable=False, server_default="both"),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.String(40), nullable=False),
        sa.Column("updated_at", sa.String(40), nullable=False),
        sa.Column("updated_by", sa.String(120), nullable=False, server_default="system"),
    )
    op.create_index("ix_llm_rules_enabled_priority", "llm_rules", ["enabled", "priority"])


def downgrade() -> None:
    op.drop_index("ix_llm_rules_enabled_priority", table_name="llm_rules")
    op.drop_table("llm_rules")
