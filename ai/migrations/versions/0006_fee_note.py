"""입장료 정리 결과 칸

Revision ID: 0006
Revises: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade():
    op.execute("""
    ALTER TABLE places
        -- 대상별 요금 ("성인 2,000원, 청소년·어린이 1,000원") 이나 덧붙는 안내 ("체험료 별도")
        ADD COLUMN fee_note text,
        -- 어떻게 정리했는지 (rules, 모델 이름). NULL 이면 아직 안 함
        ADD COLUMN fee_parsed_by text
    """)


def downgrade():
    op.execute("ALTER TABLE places DROP COLUMN fee_parsed_by, DROP COLUMN fee_note")
