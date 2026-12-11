"""places 의 검색용 임베딩을 place_search 에 채운다.
없는 곳과, 임베딩을 만든 뒤 이름·종류·소개글·태그가 바뀐 곳만 한다 (source_hash 로 판단).

    python scripts/reindex_places.py --dry-run
    python scripts/reindex_places.py

처음 채우는 비짓제주 장소는 평가 때 만들어 둔 벡터(eval/rag/runs)를 옮기고 (파일이 있을 때),
그 밖의 장소와 글이 바뀐 장소는 Gemini 로 새로 받는다.
무료 한도에 걸리면 받은 데까지 저장하고 멈추니, 한도가 풀린 뒤 다시 돌리면 이어서 한다.
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.rag.embedders import get_embedder
from app.rag.text import build_embed_text

MODEL = "gemini-embedding-001"
MODE = "name_cat_body"
RUNS = Path(__file__).resolve().parents[2] / "eval" / "rag" / "runs"
CORPUS = Path(__file__).resolve().parents[2] / "data" / "raw" / "visitjeju.json"
CHUNK = 20

# migrations/versions/0004 의 SOURCE_HASH 와 같아야 한다
SOURCE_HASH = """md5(concat_ws('|', coalesce(p.name, ''), coalesce(p.category, ''), coalesce(p.overview, ''),
    coalesce(p.visitjeju_intro, ''), coalesce(array_to_string(p.visitjeju_tags, ','), '')))"""
TODO = f"""
SELECT p.id, p.name, p.category, p.overview, p.visitjeju_id, p.visitjeju_intro, p.visitjeju_tags,
       {SOURCE_HASH}, s.place_id IS NOT NULL
FROM places p LEFT JOIN place_search s ON s.place_id = p.id AND s.model = %s
WHERE s.place_id IS NULL OR s.source_hash IS DISTINCT FROM {SOURCE_HASH}
ORDER BY p.id
"""
SAVE = """
INSERT INTO place_search (place_id, embed_text, embedding, model, source_hash)
VALUES (%s, %s, %s::vector, %s, %s)
ON CONFLICT (place_id) DO UPDATE SET
    embed_text = EXCLUDED.embed_text, embedding = EXCLUDED.embedding,
    model = EXCLUDED.model, source_hash = EXCLUDED.source_hash, updated_at = now()
"""


def text_of(row: tuple) -> str:
    """DB 의 장소 글로 임베딩할 글. 비짓제주 장소는 비짓제주 소개·태그, 아니면 TourAPI 소개글."""
    _, name, category, overview, vj_id, vj_intro, vj_tags, *_ = row
    if vj_id:
        return build_embed_text(name, category, vj_intro, ",".join(vj_tags or []) or None, MODE)
    return build_embed_text(name, category, overview, None, MODE)


def vec(v: np.ndarray) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in v) + "]"


def load_cache() -> dict[str, tuple[str, np.ndarray]]:
    """비짓제주 id -> (평가 때 쓴 글, 벡터). 평가 파일이 없으면 빈 것"""
    if not (RUNS / f"docs_{MODEL}_{MODE}.npy").exists() or not CORPUS.exists():
        return {}
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    docs = np.load(RUNS / f"docs_{MODEL}_{MODE}.npy")
    if len(docs) != len(corpus):
        raise SystemExit(f"벡터 {len(docs)}개, 비짓제주 {len(corpus)}곳. 평가 때 파일과 안 맞는다")
    return {
        p["id"]: (build_embed_text(p["name"], p["category"], p["intro"], p["tag"], MODE), docs[i])
        for i, p in enumerate(corpus)
    }


def main(dry_run: bool, limit: int | None) -> None:
    cache = load_cache()
    with psycopg.connect(settings.database_url) as conn:
        todo = conn.execute(TODO, (MODEL,)).fetchall()
        # 만들어 둔 벡터는 처음 채울 때만 쓴다. 글이 바뀐 곳은 옛 글의 벡터라 새로 받는다
        reuse = [r for r in todo if not r[8] and r[4] in cache]
        fresh = [r for r in todo if r[8] or r[4] not in cache]
        changed = sum(1 for r in todo if r[8])
        print(f"채울 곳 {len(todo)}곳 (글이 바뀐 곳 {changed}곳): "
              f"만들어 둔 벡터 옮기기 {len(reuse)}곳, 새로 받기 {len(fresh)}곳")
        if dry_run:
            return

        for r in reuse:
            text, v = cache[r[4]]
            conn.execute(SAVE, (r[0], text, vec(v), MODEL, r[7]))
        conn.commit()
        print(f"옮김 {len(reuse)}곳")

        fresh = fresh[:limit] if limit else fresh
        embedder = get_embedder(MODEL)
        done = 0
        try:
            for i in range(0, len(fresh), CHUNK):
                rows = fresh[i : i + CHUNK]
                texts = [text_of(r) for r in rows]
                for r, text, v in zip(rows, texts, embedder.embed_documents(texts)):
                    conn.execute(SAVE, (r[0], text, vec(v), MODEL, r[7]))
                conn.commit()
                done += len(rows)
        except Exception as e:  # noqa: BLE001 - 한도(429) 등 무엇이든 저장하고 멈춘다
            print(f"멈춤: {type(e).__name__} {str(e)[:100]}")
        print(f"새로 받음 {done}곳, 남음 {len(fresh) - done}곳")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="저장하지 않고 개수만 센다")
    parser.add_argument("--limit", type=int, help="새로 받을 최대 곳 수")
    args = parser.parse_args()
    main(args.dry_run, args.limit)
