"""Search and discovery.

Three complementary modes over one catalog:

  * keyword  - FTS5 full-text across title, description, tags, metadata
  * filter   - structured filters over active assets (type, tags, collection)
  * semantic - embedding cosine ranking ("natural language" / more-like-this)

Facet counts describe the whole active library, independent of filters.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing
from itertools import groupby

from . import ai
from .config import config
from .db import get_conn

SORTS = {
    "newest": "a.created_at DESC, a.id DESC",
    "oldest": "a.created_at ASC, a.id ASC",
    "name": "a.title ASC, a.id ASC",
    "largest": "a.size DESC, a.id DESC",
}


def _fts_query(q: str) -> str:
    """Turn user text into a safe FTS5 prefix query."""
    terms = [t for t in "".join(c if c.isalnum() or c.isspace() else " " for c in q).split() if t]
    return " ".join(f'"{t}"*' for t in terms)


def _tag_names(values: Sequence[str] | None) -> list[str]:
    # A single string is also accepted by the original Python API.
    if isinstance(values, str):
        values = [values]
    return sorted({v.strip().lower() for v in values or () if v.strip()})


def _matching(
    *,
    q: str = "",
    media_type: str | None = None,
    tag: Sequence[str] | None = None,
    exclude_tag: Sequence[str] | None = None,
    collection_id: int | None = None,
    sort: str = "newest",
) -> tuple[str, list, str]:
    """One row per active asset. Bind parameters in predicate order."""
    where = ["a.status = 'active'"]
    params = []
    if q.strip():
        terms = _fts_query(q)
        if terms:
            where.append("a.id IN (SELECT rowid FROM asset_fts WHERE asset_fts MATCH ?)")
            params.append(terms)
        else:
            where.append("0")  # Punctuation alone is not a valid FTS expression.
    if media_type:
        where.append("a.media_type = ?")
        params.append(media_type)
    if collection_id is not None:
        where.append("a.id IN (SELECT asset_id FROM collection_assets WHERE collection_id = ?)")
        params.append(collection_id)

    for names, exclude in [(_tag_names(tag), False), (_tag_names(exclude_tag), True)]:
        if not names:
            continue
        marks = ", ".join("?" for _ in names)
        matches = f"""SELECT at.asset_id FROM asset_tags at
                      JOIN tags t ON t.id = at.tag_id WHERE t.name IN ({marks})"""
        params.extend(names)
        if exclude:
            where.append(f"a.id NOT IN ({matches})")
        else:
            # Unique tag names and the (asset_id, tag_id) key make COUNT exact.
            where.append(f"a.id IN ({matches} GROUP BY at.asset_id HAVING COUNT(*) = ?)")
            params.append(len(names))

    return "WHERE " + " AND ".join(where), params, SORTS[sort]


def search(*, q: str = "", mode: str = "keyword", limit: int = 60,
           offset: int = 0, **filters) -> dict:
    conn = get_conn()
    semantic = mode == "semantic" and q.strip()
    where, params, order = _matching(q="" if semantic else q, **filters)
    if semantic:
        rows = conn.execute(f"SELECT a.* FROM assets a {where} AND a.embedding IS NOT NULL", params)
        return _semantic_search(q, rows, limit, offset)

    total = conn.execute(f"SELECT COUNT(*) FROM assets a {where}", params).fetchone()[0]
    rows = conn.execute(
        f"""SELECT a.id, a.uuid, a.title, a.filename, a.media_type, a.mime_type, a.ext,
                   a.size, a.width, a.height, a.alt_text, a.status, a.created_at
            FROM assets a {where} ORDER BY {order} LIMIT ? OFFSET ?""",
        [*params, limit, offset],
    )
    return {
        "total": total,
        "items": [dict(r) for r in rows],
        "facets": _facets("active"),
        "mode": mode,
    }


def export_csv(**filters) -> Iterator[str]:
    """Stream the ordered catalog in chunks, without a per-asset tag query."""
    where, params, order = _matching(**filters)
    sql = f"""
        SELECT a.uuid, a.title, a.description, a.filename, a.media_type, a.created_at, t.name
        FROM assets a
        LEFT JOIN asset_tags at ON at.asset_id = a.id
        LEFT JOIN tags t ON t.id = at.tag_id
        {where}
        ORDER BY {order}, t.name
    """
    buffer = io.StringIO(newline="")
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(["uuid", "title", "description", "filename", "media_type", "tags", "created_at"])

    # A streaming response can resume on different workers. Own the cursor's
    # connection for its lifetime rather than borrowing a thread-local one.
    with closing(sqlite3.connect(config.db_path, check_same_thread=False)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(sql, params)
        # Every allowed order ends with a unique id, keeping each asset contiguous.
        for _, group in groupby(rows, key=lambda r: r["uuid"]):
            row = next(group)
            tags = [row["name"]] if row["name"] is not None else []
            tags.extend(r["name"] for r in group)
            writer.writerow([row["uuid"], row["title"], row["description"], row["filename"],
                             row["media_type"], json.dumps(tags, ensure_ascii=False), row["created_at"]])
            if buffer.tell() >= 65536:
                yield buffer.getvalue()
                buffer.seek(0)
                buffer.truncate()
    if buffer.tell():
        yield buffer.getvalue()


def _semantic_search(q, rows, limit, offset) -> dict:
    qvec = ai.embed(q)
    scored = []
    for r in rows:
        score = ai.cosine(qvec, ai.unpack_embedding(r["embedding"]))
        scored.append((score, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    page = scored[offset:offset + limit]
    items = []
    for score, r in page:
        card = _card(dict(r))
        card["score"] = round(score, 4)
        items.append(card)
    return {"total": len(scored), "items": items, "facets": _facets("active"), "mode": "semantic"}


def more_like(asset_id: int, limit: int = 12) -> list[dict]:
    conn = get_conn()
    base = conn.execute("SELECT embedding FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if not base or not base["embedding"]:
        return []
    bvec = ai.unpack_embedding(base["embedding"])
    rows = conn.execute(
        "SELECT * FROM assets WHERE id != ? AND status = 'active' AND embedding IS NOT NULL",
        (asset_id,),
    ).fetchall()
    scored = [(ai.cosine(bvec, ai.unpack_embedding(r["embedding"])), r) for r in rows]
    scored.sort(key=lambda x: x[0], reverse=True)
    out = []
    for score, r in scored[:limit]:
        card = _card(dict(r))
        card["score"] = round(score, 4)
        out.append(card)
    return out


def _facets(status: str) -> dict:
    conn = get_conn()
    media = conn.execute(
        "SELECT media_type, COUNT(*) c FROM assets WHERE status = ? GROUP BY media_type ORDER BY c DESC",
        (status,),
    ).fetchall()
    tags = conn.execute(
        """SELECT t.name, COUNT(*) c FROM tags t
           JOIN asset_tags at ON at.tag_id = t.id
           JOIN assets a ON a.id = at.asset_id AND a.status = ?
           GROUP BY t.name ORDER BY c DESC LIMIT 25""",
        (status,),
    ).fetchall()
    return {
        "media_types": [{"value": r["media_type"], "count": r["c"]} for r in media],
        "tags": [{"value": r["name"], "count": r["c"]} for r in tags],
    }


def _card(a: dict) -> dict:
    """Compact asset representation for grid/list views."""
    return {
        "id": a["id"],
        "uuid": a["uuid"],
        "title": a["title"],
        "filename": a["filename"],
        "media_type": a["media_type"],
        "mime_type": a["mime_type"],
        "ext": a["ext"],
        "size": a["size"],
        "width": a["width"],
        "height": a["height"],
        "alt_text": a["alt_text"],
        "status": a["status"],
        "created_at": a["created_at"],
    }
