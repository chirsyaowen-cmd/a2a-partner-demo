import tempfile
import hashlib
import json
import sqlite3
import unittest
from pathlib import Path
from uuid import uuid4

import httpx

import directory


TOKEN = "shared-demonstration-token"
OWNER_KEY = "owner-secret-1"
OWNER_ID = str(uuid4())
PROJECT_ID = str(uuid4())


def card(*, kind="project", revision=1, active=True, url="https://founder.example", project_id=PROJECT_ID,
         owner_id=OWNER_ID):
    project_id = project_id if kind == "project" else None
    entry_id = f"{owner_id}:{project_id}" if project_id else f"{owner_id}:investor"
    return entry_id, {
        "id": entry_id,
        "owner_id": owner_id,
        "kind": kind,
        "project_id": project_id,
        "name": "项目甲" if project_id else "投资人甲",
        "url": url,
        "summary": "工业 AI 项目" if project_id else "关注种子轮工业 AI",
        "fields": {"stages": ["种子轮"], "sectors": ["工业 AI"], "support": ["试点客户"]},
        "revision": revision,
        "active": active,
        "evidence_revision": f"evidence-{revision}",
    }


def headers(*, token=TOKEN, key=OWNER_KEY):
    return {"Authorization": f"Bearer {token}", "X-Owner-Key": key}


class DirectoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.app = directory.create_app(self.data, TOKEN)
        self.client = httpx.AsyncClient(base_url="http://directory.test",
                                        transport=httpx.ASGITransport(app=self.app))

    async def asyncTearDown(self):
        await self.client.aclose()
        self.temp.cleanup()

    async def test_requires_bearer_for_all_api_routes(self):
        entry_id, payload = card()
        self.assertEqual((await self.client.get("/changes")).status_code, 401)
        self.assertEqual((await self.client.get(f"/entries/{entry_id}", headers=headers())).status_code, 404)
        response = await self.client.put(f"/entries/{entry_id}", json=payload, headers=headers(token="wrong"))
        self.assertEqual(response.status_code, 401)

    async def test_put_is_revision_idempotent_and_owner_key_bound(self):
        entry_id, first = card()
        url = f"/entries/{entry_id}"
        created = await self.client.put(url, json=first, headers=headers())
        self.assertEqual(created.status_code, 201)
        self.assertTrue(created.json()["changed"])
        same = await self.client.put(url, json=first, headers=headers())
        self.assertEqual(same.status_code, 200)
        self.assertFalse(same.json()["changed"])
        self.assertEqual(same.json()["cursor"], created.json()["cursor"])
        conflict = await self.client.put(url, json={**first, "summary": "不同内容"}, headers=headers())
        self.assertEqual(conflict.status_code, 409)
        unauthorized = await self.client.put(url, json={**first, "revision": 2}, headers=headers(key="other-secret"))
        self.assertEqual(unauthorized.status_code, 403)
        altered_owner = await self.client.put(url, json={**first, "owner_id": str(uuid4())}, headers=headers())
        self.assertEqual(altered_owner.status_code, 400)

        second_id, second_project = card(project_id=str(uuid4()))
        self.assertEqual((await self.client.put(f"/entries/{second_id}", json=second_project,
                                                headers=headers())).status_code, 201)
        other_key = await self.client.put(f"/entries/{second_id}",
                                          json={**second_project, "revision": 2},
                                          headers=headers(key="another-owner-secret"))
        self.assertEqual(other_key.status_code, 403)

    async def test_changes_are_ordered_and_pagination_does_not_skip_revisions(self):
        entry_id, first = card()
        url = f"/entries/{entry_id}"
        cursors = []
        for rev in range(1, 5):
            payload = {**first, "revision": rev, "evidence_revision": f"evidence-{rev}",
                       "summary": f"摘要版本 {rev}", "active": rev != 4}
            if rev == 4:
                payload["evidence_revision"] = ""
            response = await self.client.put(url, json=payload, headers=headers())
            self.assertEqual(response.status_code, 201)
            cursors.append(response.json()["cursor"])
        auth = {"Authorization": f"Bearer {TOKEN}"}
        page1 = (await self.client.get("/changes?after=0&limit=2", headers=auth)).json()
        page2 = (await self.client.get(f"/changes?after={page1['cursor']}&limit=2", headers=auth)).json()
        self.assertEqual([entry["revision"] for entry in page1["entries"]], [1, 2])
        self.assertTrue(page1["has_more"])
        self.assertEqual([entry["revision"] for entry in page2["entries"]], [3, 4])
        self.assertFalse(page2["entries"][-1]["active"])
        self.assertEqual(page2["entries"][-1]["evidence_revision"], "")
        self.assertFalse(page2["has_more"])
        self.assertEqual(page2["cursor"], cursors[-1])

    async def test_rejects_invalid_card_schema(self):
        entry_id, original = card()
        invalids = [
            {"url": "https://example.com/path"},
            {"url": "https://user:pass@example.com"},
            {"url": "javascript://example.com"},
            {"fields": {"stages": "种子轮", "sectors": [], "support": []}},
            {"revision": True},
            {"kind": "project", "project_id": None},
            {"active": 1},
        ]
        for changes in invalids:
            response = await self.client.put(f"/entries/{entry_id}", json={**original, **changes}, headers=headers())
            self.assertEqual(response.status_code, 400, changes)

    async def test_investor_demo_card_may_have_no_endpoint(self):
        entry_id, investor = card(kind="investor", url="")
        response = await self.client.put(f"/entries/{entry_id}", json=investor, headers=headers())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["entry"]["url"], "")

    async def test_persistence_and_paging_validation(self):
        entry_id, payload = card()
        response = await self.client.put(f"/entries/{entry_id}", json=payload, headers=headers())
        self.assertEqual(response.status_code, 201)
        await self.client.aclose()
        self.app = directory.create_app(self.data, TOKEN)
        self.client = httpx.AsyncClient(base_url="http://directory.test",
                                        transport=httpx.ASGITransport(app=self.app))
        auth = {"Authorization": f"Bearer {TOKEN}"}
        result = await self.client.get(f"/entries/{entry_id}", headers=auth)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["entry"], payload)
        self.assertEqual((await self.client.get("/changes?after=-1", headers=auth)).status_code, 400)
        self.assertEqual((await self.client.get("/changes?limit=9999", headers=auth)).status_code, 400)

    async def test_legacy_per_card_keys_migrate_to_one_owner_identity(self):
        first_id, first = card()
        second_id, second = card(project_id=str(uuid4()))
        db_path = self.data / "directory.sqlite"
        await self.client.aclose()
        db_path.unlink()
        first_hash = hashlib.sha256(OWNER_KEY.encode()).hexdigest()
        second_hash = hashlib.sha256(b"legacy-second-card-key").hexdigest()
        with sqlite3.connect(db_path) as db:
            db.execute("""CREATE TABLE entries (
                id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, owner_key_hash TEXT NOT NULL,
                card_json TEXT NOT NULL, revision INTEGER NOT NULL, active INTEGER NOT NULL,
                updated_cursor INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE changes (
                cursor INTEGER PRIMARY KEY AUTOINCREMENT, entry_id TEXT NOT NULL,
                revision INTEGER NOT NULL, card_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                UNIQUE(entry_id, revision))""")
            for entry_id, payload, key_hash in ((first_id, first, first_hash),
                                                (second_id, second, second_hash)):
                db.execute("INSERT INTO entries VALUES(?,?,?,?,?,?,?)",
                           (entry_id, OWNER_ID, key_hash, json.dumps(payload), 1, 1, 0))
        with sqlite3.connect(db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM entries").fetchone()[0], 2)
        self.client = httpx.AsyncClient(base_url="http://directory.test",
                                        transport=httpx.ASGITransport(app=self.app))
        accepted = await self.client.put(f"/entries/{second_id}",
                                         json={**second, "revision": 2}, headers=headers())
        self.assertEqual(accepted.status_code, 201)
        rejected = await self.client.put(f"/entries/{second_id}",
                                         json={**second, "revision": 3},
                                         headers=headers(key="legacy-second-card-key"))
        self.assertEqual(rejected.status_code, 403)
