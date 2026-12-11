"""임베딩을 만든 원문 해시. 장소 글이 바뀐 곳만 다시 임베딩하려고

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"

# scripts/reindex_places.py 의 SOURCE_HASH 와 같아야 한다
SOURCE_HASH = """md5(concat_ws('|', coalesce(p.name, ''), coalesce(p.category, ''), coalesce(p.overview, ''),
    coalesce(p.visitjeju_intro, ''), coalesce(array_to_string(p.visitjeju_tags, ','), '')))"""


def upgrade():
    op.execute("ALTER TABLE place_search ADD COLUMN source_hash text")
    # 지금 있는 임베딩은 지금 장소 글로 만든 것으로 본다 (원본 파일과 DB 가 같은 것 확인함)
    op.execute(f"UPDATE place_search s SET source_hash = {SOURCE_HASH} FROM places p WHERE p.id = s.place_id")


def downgrade():
    op.execute("ALTER TABLE place_search DROP COLUMN source_hash")
