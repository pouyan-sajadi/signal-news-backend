import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "offline-test-key")
os.environ.setdefault("LLM_API_KEY", "offline-test-key")
os.environ.setdefault("LLM_BASE_URL", "https://example.invalid/v1")
os.environ.setdefault("LLM_MODEL", "offline-test-model")
os.environ.setdefault("SERPAPI_API_KEY", "offline-test-key")

import backend_app
from app.report_shares import share_database


TITLE = 'Market "changes" & outlook'
MARKDOWN = '[Source](https://example.com/article)\n\n<script>alert(1)</script>\n\n![pixel](https://example.com/pixel.gif)'


class MemoryDatabase:
    def __init__(self):
        self.rows = {"shared_reports": [], "user_report_history": []}
        self.auth = SimpleNamespace(get_user=lambda jwt: SimpleNamespace(user=SimpleNamespace(id=jwt)))

    def table(self, name):
        return Query(self.rows[name])


class Query:
    def __init__(self, rows):
        self.rows = rows
        self.filters = {}

    def select(self, columns):
        self.columns = columns.split(",")
        return self

    def upsert(self, row, *, on_conflict, ignore_duplicates):
        keys = on_conflict.split(",")
        if not (ignore_duplicates and any(
            all(existing[key] == row[key] for key in keys) for existing in self.rows
        )):
            self.rows.append({"id": str(uuid4()), **row})
        self.columns = []
        return self

    def delete(self):
        self.columns = None
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def limit(self, count):
        return self

    def execute(self):
        def matches(row):
            return all((row["report_summary"]["job_id"] if key == "report_summary->>job_id" else row[key]) == value
                       for key, value in self.filters.items())

        if self.columns is None:
            self.rows[:] = [row for row in self.rows if not matches(row)]
            return SimpleNamespace(data=[])
        return SimpleNamespace(data=[{key: row[key] for key in self.columns}
                                     for row in self.rows if matches(row)])


class ReportShareTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        backend_app.app.dependency_overrides[share_database] = lambda: self.db
        self.addCleanup(backend_app.app.dependency_overrides.pop, share_database)
        self.client = self.enterContext(TestClient(backend_app.app))
        self.report_id = str(uuid4())
        self.job = backend_app.ReportJob(update={
            "status": "completed", "step": "editing",
            "data": {"topic": TITLE, "agent_details": {"editing": MARKDOWN, "internal": "private payload"}},
        })
        self.enterContext(patch.dict(backend_app.report_jobs, {self.report_id: self.job}))

    def change(self, action, body, *, report_id=None, auth=None):
        url = f"/api/report-sharing/{report_id or self.report_id}/{action}"
        return self.client.post(url, json=body, headers={"Authorization": f"Bearer {auth}"} if auth else {})

    def proof(self):
        response = self.client.get(f"/report-jobs/{self.report_id}", headers={"X-Report-Key": self.job.share_key})
        return response.json()["data"]["share_proof"]

    def test_private_polling_and_history_do_not_publish_automatically(self):
        path = f"/report-jobs/{self.report_id}"
        for headers in ({}, {"X-Report-Key": "wrong"}):
            self.assertNotIn("share_proof", self.client.get(path, headers=headers).json()["data"])
        self.assertEqual(len(self.proof()), 64)
        self.assertEqual(self.client.get(f"/s/{self.report_id}").status_code, 404)
        self.assertEqual(self.change("publish", {"title": TITLE, "markdown": MARKDOWN}).status_code, 401)
        self.assertEqual(self.db.rows["shared_reports"], [])

    def test_guest_share_survives_job_removal_and_can_be_revoked(self):
        proof = self.proof()
        backend_app.report_jobs.pop(self.report_id)
        payload = {"title": TITLE, "markdown": MARKDOWN, "proof": proof}
        published = self.change("publish", payload)
        self.assertEqual(published.status_code, 200)
        share_id = published.json()["id"]
        self.assertEqual(self.change("publish", payload).json(), {"id": share_id})
        self.assertEqual(self.change("status", {"proof": proof}).json(), {"id": share_id})

        with TestClient(backend_app.app) as signed_out:
            shared = signed_out.get(f"/s/{share_id}")
            self.assertEqual(shared.status_code, 200)
            self.assertIn("noindex", shared.headers["x-robots-tag"])
            self.assertEqual(shared.headers["cache-control"], "no-store")
            self.assertIn('property="og:title" content="Market &quot;changes&quot; &amp; outlook"', shared.text)
            self.assertIn('href="https://example.com/article"', shared.text)
            for unwanted in (proof, self.report_id, "private payload", "<script>", "<img"):
                self.assertNotIn(unwanted, shared.text)
            self.assertEqual(signed_out.head(f"/s/{share_id}").status_code, 200)

        self.change("revoke", {"proof": "0" * 64})
        self.assertEqual(self.client.get(f"/s/{share_id}").status_code, 200)
        self.assertEqual(self.change("revoke", {"proof": proof}).json(), {"id": None})
        self.assertEqual(self.client.get(f"/s/{share_id}").status_code, 404)
        self.assertNotEqual(self.change("publish", payload).json()["id"], share_id)

    def test_proof_cannot_publish_changed_text_or_another_report(self):
        proof = self.proof()
        base = {"title": TITLE, "markdown": MARKDOWN, "proof": proof}
        self.assertEqual(self.change("publish", {**base, "markdown": "Something else"}).status_code, 403)
        self.assertEqual(self.change("publish", base, report_id=str(uuid4())).status_code, 403)
        self.assertEqual(self.db.rows["shared_reports"], [])

    def test_only_owner_can_publish_older_signed_in_report(self):
        self.db.rows["user_report_history"].append({"user_id": "owner", "report_summary": {
            "job_id": self.report_id, "topic": TITLE, "final_report_data": {"editing": MARKDOWN},
        }})
        self.assertEqual(self.change("publish", {}, auth="other-user").status_code, 404)
        published = self.change("publish", {}, auth="owner")
        self.assertEqual(published.status_code, 200)
        self.assertIsNotNone(published.json()["id"])


if __name__ == "__main__":
    unittest.main()
