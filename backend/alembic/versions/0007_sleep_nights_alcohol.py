"""sleep nights and alcohol log: профиль ночи (первые 3 ч сна) и отметки об алкоголе

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-13 12:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = '0007'
down_revision: str | Sequence[str] | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('sleep_nights',
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('sleep_start_utc', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('sleep_start_local', sa.DateTime(), nullable=True),
    sa.Column('sleep_s', sa.Integer(), nullable=True),
    sa.Column('early_hr', sa.Float(), nullable=True),
    sa.Column('late_hr', sa.Float(), nullable=True),
    sa.Column('early_hrv', sa.Float(), nullable=True),
    sa.Column('late_hrv', sa.Float(), nullable=True),
    sa.Column('bb_change', sa.Integer(), nullable=True),
    sa.Column('sleep_stress', sa.Float(), nullable=True),
    sa.Column('resting_hr', sa.Integer(), nullable=True),
    sa.Column('fetched_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('date')
    )
    op.create_table('alcohol_log',
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('drinks', sa.Float(), nullable=False),
    sa.Column('note', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('date')
    )


def downgrade() -> None:
    op.drop_table('alcohol_log')
    op.drop_table('sleep_nights')
