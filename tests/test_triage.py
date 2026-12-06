import os, pathlib, tempfile, unittest
from unittest.mock import patch

from triage import agent, db, gh, retrieve
from triage.__main__ import feedback, triage_one, triage_pr


def _vec(seed=0):
    v = [0.0] * 384
    v[seed % 384] = 1.0
    return v


def _seed_graph(store):
    conn = db.connect(store)
    conn.execute(db.UPSERT_ISSUES, {"rows": [
        dict(id="acme/app#1", repo="acme/app", number=1, title="Parser panic on empty input",
             body="Crashes when input is empty", state="closed", state_reason="completed",
             created="2026-01-01T00:00:00Z", embedding=_vec(1)),
    ]})
    conn.execute(db.UPSERT_PRS, {"rows": [
        dict(id="acme/app#10", repo="acme/app", number=10, title="fix(parser): guard empty input",
             body="Fixes #1", merged="2026-01-05T00:00:00Z", state="merged", embedding=_vec(1)),
        dict(id="acme/app#11", repo="acme/app", number=11, title="feat(parser): add streaming tokens",
             body="", merged="2026-02-01T00:00:00Z", state="merged", embedding=_vec(2)),
    ]})
    conn.execute("""
        MATCH (p1:PullRequest {id: 'acme/app#10'}), (p2:PullRequest {id: 'acme/app#11'}), (i:Issue {id: 'acme/app#1'})
        MERGE (u1:User {login: 'alice'}) MERGE (u2:User {login: 'bob'})
        MERGE (f1:File {path: 'src/parser/mod.rs'}) MERGE (f2:File {path: 'tests/parser_test.rs'})
        MERGE (u1)-[:AUTHORED]->(p1) MERGE (u2)-[:REVIEWED]->(p1)
        MERGE (u1)-[:AUTHORED]->(p2)
        MERGE (p1)-[:FIXES]->(i)
        MERGE (p1)-[:TOUCHES]->(f1) MERGE (p1)-[:TOUCHES]->(f2)
        MERGE (p2)-[:TOUCHES]->(f1) MERGE (p2)-[:TOUCHES]->(f2)
    """)
    conn.close()


class TriageTests(unittest.TestCase):
    def test_gh_safety_guards_and_assign_pr(self):
        with patch.dict(os.environ, {"TRIAGE_POST": "1", "GITHUB_REPOSITORY": "relatedb/relate"}, clear=False):
            self.assertFalse(gh._can_write("relatedb/relate"))
            self.assertFalse(gh.assign_pr("relatedb/relate", 1, reviewers=["alice"], labels=["bug"]))

        with patch.dict(os.environ, {"TRIAGE_POST": "0", "GITHUB_REPOSITORY": "acme/app"}, clear=False):
            self.assertFalse(gh._can_write("acme/app"))
            self.assertFalse(gh.post_comment("acme/app", 1, "hi"))

        calls = []
        class FakeResp:
            status_code = 200
            def raise_for_status(self): pass

        def fake_post(url, json=None, headers=None, timeout=None):
            calls.append((url, json))
            return FakeResp()

        with patch.dict(os.environ, {"TRIAGE_POST": "1", "GITHUB_REPOSITORY": "acme/app"}, clear=False), \
             patch("triage.gh.requests.post", side_effect=fake_post):
            self.assertTrue(gh.assign_pr("acme/app", 42, reviewers=["alice"], assignees=["alice"], labels=["bug"]))
            self.assertEqual([u for u, _ in calls], [
                "https://api.github.com/repos/acme/app/pulls/42/requested_reviewers",
                "https://api.github.com/repos/acme/app/issues/42/assignees",
                "https://api.github.com/repos/acme/app/issues/42/labels",
            ])

    def test_agent_heuristics(self):
        pr_res = agent.heuristic_pr(
            {"title": "fix(parser): handle EOF", "files": ["src/parser/mod.rs", "docs/cli.md"]},
            owners=[{"login": "alice", "prs": 5}, {"login": "bob", "prs": 2}],
            cochanged=[{"path": "tests/parser_test.rs", "together": 3}],
            overlap_prs=[],
        )
        self.assertEqual(pr_res["reviewers"], ["alice", "bob"])
        self.assertEqual(pr_res["assignees"], ["alice"])
        self.assertEqual(pr_res["risk"], "medium")
        self.assertIn("bug", pr_res["labels"])
        self.assertIn("documentation", pr_res["labels"])

        issue_res = agent.heuristic([], pr_cands=[{"id": "acme/app#10", "vec_score": 0.91}],
                                    own=[{"login": "alice", "prs": 4}])
        self.assertEqual(issue_res["kind"], "new")
        self.assertEqual(issue_res["assignee"], "alice")
        self.assertEqual(issue_res["confidence"], 0.91)

    def test_retrieve_owners_cochange_and_directory_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            store = os.path.join(td, "t.rl")
            _seed_graph(store)
            conn = db.connect(store, read_only=True)

            own = retrieve.owners(conn, ["src/parser/new_file.rs"], author="bob", limit=3)
            self.assertEqual(len(own), 1)
            self.assertEqual(own[0]["login"], "alice")
            self.assertEqual(own[0]["via"], "directory")

            co = retrieve.cochanged_files(conn, ["src/parser/mod.rs"], limit=3)
            self.assertEqual(co[0]["path"], "tests/parser_test.rs")
            self.assertEqual(co[0]["together"], 2)

            ov = retrieve.overlapping_prs(conn, ["src/parser/mod.rs"], limit=3)
            self.assertEqual(len(ov), 2)
            conn.close()

    def test_triage_pr_issue_and_feedback_lifecycle(self):
        with tempfile.TemporaryDirectory() as td:
            store = os.path.join(td, "t.rl")
            _seed_graph(store)
            old_cwd = os.getcwd()
            os.chdir(td)
            try:
                with patch("triage.__main__.embed", side_effect=lambda texts: [_vec(1) for _ in texts]), \
                     patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": "", "TRIAGE_POST": "0",
                                             "GITHUB_REPOSITORY": "acme/app"}, clear=False):
                    pr_comment = triage_pr(dict(
                        id="acme/app#99", repo="acme/app", number=99,
                        title="fix(parser): prevent panic on blank line", body="",
                        author="carol", files=["src/parser/mod.rs"],
                    ), store, "acme/app")
                    self.assertIn("`alice`", pr_comment)
                    self.assertIn("tests/parser_test.rs", pr_comment)
                    self.assertTrue(pathlib.Path("runs/pr-99.json").exists())

                    issue_comment = triage_one(dict(
                        id="acme/app#2", repo="acme/app", number=2,
                        title="Parser panic on empty input", body="Crashes on empty file",
                        author="carol", created="2026-03-01T00:00:00Z",
                    ), store, "acme/app")
                    self.assertIn("Likely duplicate of #1", issue_comment)
                    self.assertIn("Related merged PRs", issue_comment)

                    with patch.dict(os.environ, {"COMMENT_BODY": "/triage accept", "COMMENT_AUTHOR": "alice"}):
                        feedback(store, 99)
                        feedback(store, 2)

                    conn = db.connect(store, read_only=True)
                    statuses = db.rows(conn, "MATCH (v:Verdict)-[:ABOUT]->(n) RETURN n.id AS id, v.status AS s")
                    dups = db.rows(conn, "MATCH (a:Issue {id: 'acme/app#2'})-[r:DUPLICATE_OF]->(b:Issue {id: 'acme/app#1'}) RETURN r.source AS src")
                    conn.close()
                    self.assertEqual({r["id"]: r["s"] for r in statuses},
                                     {"acme/app#99": "accepted", "acme/app#2": "accepted"})
                    self.assertEqual(dups, [{"src": "triage-accepted"}])
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
