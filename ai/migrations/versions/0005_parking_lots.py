"""공영주차장 테이블

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    # 전국주차장정보표준데이터 중 제주. data/scripts/collect_parking.py 가 통째로 바꿔 넣는다
    op.execute("""
    CREATE TABLE parking_lots (
        id             text PRIMARY KEY,
        name           text NOT NULL,
        lat            double precision NOT NULL,
        lng            double precision NOT NULL,
        address        text,
        kind           text NOT NULL,
        spaces         integer NOT NULL,
        fee_type       text NOT NULL,
        basic_minutes  integer,
        basic_charge   integer,
        reference_date date,
        raw            jsonb NOT NULL DEFAULT '{}',
        updated_at     timestamptz NOT NULL DEFAULT now()
    )
    """)


def downgrade():
    op.execute("DROP TABLE parking_lots")
