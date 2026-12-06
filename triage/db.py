import os, pathlib, relate

SCHEMA = [
    "CREATE CONSTRAINT issue_id IF NOT EXISTS FOR (i:Issue) REQUIRE i.id IS UNIQUE",
    "CREATE CONSTRAINT pr_id IF NOT EXISTS FOR (p:PullRequest) REQUIRE p.id IS UNIQUE",
    "CREATE CONSTRAINT user_login IF NOT EXISTS FOR (u:User) REQUIRE u.login IS UNIQUE",
    "CREATE CONSTRAINT file_path IF NOT EXISTS FOR (f:File) REQUIRE f.path IS UNIQUE",
    "CREATE CONSTRAINT label_name IF NOT EXISTS FOR (l:Label) REQUIRE l.name IS UNIQUE",
    "CREATE FULLTEXT INDEX issue_text IF NOT EXISTS FOR (i:Issue) ON EACH [i.title, i.body]",
    "CREATE VECTOR INDEX issue_embedding IF NOT EXISTS FOR (i:Issue) ON (i.embedding) "
    "OPTIONS {indexConfig: {`vector.dimensions`: 384, `vector.similarity_function`: 'cosine'}}",
    "CREATE FULLTEXT INDEX pr_text IF NOT EXISTS FOR (p:PullRequest) ON EACH [p.title, p.body]",
    "CREATE VECTOR INDEX pr_embedding IF NOT EXISTS FOR (p:PullRequest) ON (p.embedding) "
    "OPTIONS {indexConfig: {`vector.dimensions`: 384, `vector.similarity_function`: 'cosine'}}",
]

UPSERT_ISSUES = """
UNWIND $rows AS r
MERGE (i:Issue {id: r.id})
SET i.repo = r.repo, i.number = r.number, i.title = r.title, i.body = r.body,
    i.state = r.state, i.state_reason = r.state_reason, i.created = r.created,
    i.embedding = r.embedding
"""

UPSERT_PRS = """
UNWIND $rows AS r
MERGE (p:PullRequest {id: r.id})
SET p.repo = r.repo, p.number = r.number, p.title = r.title, p.body = r.body,
    p.merged = r.merged, p.state = r.state, p.embedding = r.embedding
"""

def store_path(p=None):
    return str(pathlib.Path(p or os.environ.get("TRIAGE_STORE", "work/triage.rl")).resolve())

def connect(path=None, read_only=False):
    path = store_path(path)
    if read_only:
        return relate.connect(path, read_only=True)
    pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = relate.connect(path)
    for stmt in SCHEMA:
        conn.execute(stmt)
    return conn

def rows(conn, query, **params):
    return [r.data() for r in conn.execute(query, params)]

def ensure_pr_embeddings(conn):
    """Backfill embeddings on merged PullRequests when upgrading an older store."""
    missing = rows(conn, "MATCH (p:PullRequest) WHERE p.embedding IS NULL "
                         "RETURN p.id AS id, p.title AS title, p.body AS body")
    if not missing:
        return 0
    from .embed import embed, text_of
    for start in range(0, len(missing), 100):
        chunk = missing[start:start + 100]
        vecs = embed(text_of(p["title"], p.get("body")) for p in chunk)
        conn.execute("UNWIND $rows AS r MATCH (p:PullRequest {id: r.id}) SET p.embedding = r.embedding",
                     {"rows": [{"id": p["id"], "embedding": v} for p, v in zip(chunk, vecs)]})
    return len(missing)