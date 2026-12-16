"""End-to-end library queries against an isolated, deterministic catalog."""
import threading

import pytest
from fastapi.testclient import TestClient

from keepstack import db, ingest
from keepstack.app import app
from keepstack.config import config


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Keep both the test thread and ASGI workers away from any existing catalog.
    monkeypatch.setattr(db, "_local", threading.local())
    for name in ("data_dir", "blob_dir", "thumb_dir", "cache_dir"):
        monkeypatch.setattr(config, name, tmp_path)
    monkeypatch.setattr(config, "db_path", tmp_path / "library.db")
    with TestClient(app) as http:
        login = http.post("/api/auth/login", json={
            "username": config.admin_user, "password": config.admin_password,
        })
        http.headers["Authorization"] = "Bearer " + login.json()["token"]
        yield http
    db.get_conn().close()


def add_asset(key, *, title="Harbor", tags=("approved", "campaign"),
              media="image", status="active", collection=1, day=1):
    conn = db.get_conn()
    created = f"2026-01-{day:02}T00:00:00Z"
    asset_id = conn.execute(
        """INSERT INTO assets
           (uuid, sha256, storage_key, filename, title, media_type, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (key, key, key, key + ".jpg", title, media, status, created, created),
    ).lastrowid
    ingest._set_tags(conn, asset_id, [(tag, 1.0) for tag in tags], "manual")
    if collection:
        conn.execute("INSERT OR IGNORE INTO collections (id, uuid, name, created_at) VALUES (?,?,?,?)",
                     (collection, str(collection), "Photos", created))
        conn.execute("INSERT INTO collection_assets (collection_id, asset_id) VALUES (?,?)",
                     (collection, asset_id))
    ingest.reindex_fts(asset_id)


FILTERS = {
    "q": '  "harb"*?! ', "collection_id": 1, "media_type": "image",
    "tag": [" Approved ", "approved", "CAMPAIGN"],
    "exclude_tag": ["internal", "DRAFT", "draft"],
}


def page(client, **params):
    response = client.get("/api/assets", params=params)
    assert response.status_code == 200, response.text
    data = response.json()
    return data["total"], [a["uuid"] for a in data["items"]]


def test_intersection_and_exact_tags(client):
    add_asset("hit")
    add_asset("other", collection=2)
    add_asset("text", title="City")
    add_asset("movie", media="video")
    add_asset("private", tags=("approved", "campaign", "internal"))
    add_asset("early", tags=("approved", "campaign", "draft"))
    add_asset("part", tags=("approved", "campaigning"))
    add_asset("missing", tags=("campaign",))
    add_asset("deleted", status="deleted")
    assert page(client, **FILTERS) == (1, ["hit"])
    assert page(client, **dict(FILTERS, exclude_tag=["aPproved"])) == (0, [])
    assert page(client, **dict(FILTERS, q="  \t ")) == (2, ["text", "hit"])
    assert page(client, **dict(FILTERS, tag="unknown")) == (0, [])
    assert page(client, q='?! "*()') == (0, [])
    assert page(client, tag="campaigning") == (1, ["part"])


def test_paging_with_ties(client):
    for key, day in [("a", 2), ("b", 1), ("c", 1), ("d", 1), ("e", 3)]:
        add_asset(key, day=day)
    expected = ["b", "c", "d", "a", "e"]
    for sort, order in [("oldest", expected), ("newest", expected[::-1])]:
        for offset in range(0, 7, 2):
            assert page(client, **FILTERS, sort=sort, limit=2, offset=offset) == (
                5, order[offset:offset + 2]
            )


@pytest.mark.parametrize("params", [
    {"offset": -1}, {"offset": 2**63}, {"limit": 0}, {"limit": -1},
    {"limit": 201}, {"limit": "abc"}, {"collection_id": 2**63},
    {"sort": "bad"}, {"status": "deleted"},
])
def test_invalid_query(client, params):
    assert client.get("/api/assets", params=params).status_code == 422
