import re
from .db import rows

STOP = {"the", "and", "for", "with", "when", "not", "does", "from", "this", "that", "are", "can", "bug", "error", "issue"}

def ft_query(title):
    """Relate's full-text parser wants plain terms only: no grouping, ranges or modifiers."""
    words = dict.fromkeys(w.lower() for w in re.findall(r"[A-Za-z0-9]{3,}", title))
    return " ".join([w for w in words if w not in STOP][:12])

def _search(conn, kind, index, param, k):
    return rows(conn, f"""
        MATCH (i:Issue) SEARCH i IN ({kind} INDEX {index} FOR $p LIMIT {int(k)}) SCORE AS score
        RETURN i.id AS id, i.title AS title, i.state AS state, i.created AS created, score""", p=param)

def candidates(conn, issue_id, title, vec, k=5, mode="hybrid", before=None, exclude=()):
    """Full-text and vector search, fused by reciprocal rank. `before` hides later issues (evaluation)."""
    lists = {}
    q = ft_query(title)
    if mode in ("hybrid", "fulltext") and q:
        lists["ft"] = _search(conn, "FULLTEXT", "issue_text", q, 30)
    if mode in ("hybrid", "vector"):
        lists["vec"] = _search(conn, "VECTOR", "issue_embedding", vec, 30)
    out = {}
    for name, hits in lists.items():
        hits = [h for h in hits if h["id"] != issue_id and h["id"] not in exclude
                and (before is None or h["created"] < before)]
        for rank, h in enumerate(hits, 1):
            c = out.setdefault(h["id"], {**h, "ft_rank": None, "vec_rank": None, "vec_score": None, "rrf": 0.0})
            c[f"{name}_rank"] = rank
            c["rrf"] += 1.0 / (60 + rank)
            if name == "vec":
                c["vec_score"] = h["score"]
    return sorted(out.values(), key=lambda c: -c["rrf"])[:k]

def evidence(conn, cand_id):
    """Candidate -> (duplicate chain) -> root -> fixing PR -> files and people."""
    return rows(conn, """
        MATCH (c:Issue {id: $id})-[:DUPLICATE_OF]->{0,5}(root:Issue)<-[:FIXES]-(pr:PullRequest)
        OPTIONAL MATCH (pr)-[:TOUCHES]->(f:File)
        OPTIONAL MATCH (a:User)-[:AUTHORED]->(pr)
        OPTIONAL MATCH (r:User)-[:REVIEWED]->(pr)
        RETURN root.id AS root, pr.id AS pr, pr.title AS pr_title,
               collect(DISTINCT f.path) AS files,
               collect(DISTINCT a.login) AS authors,
               collect(DISTINCT r.login) AS reviewers
        LIMIT 3""", id=cand_id)

def owners(conn, files):
    if not files:
        return []
    return rows(conn, """
        UNWIND $files AS path
        MATCH (:File {path: path})<-[:TOUCHES]-(pr:PullRequest)<-[:AUTHORED|REVIEWED]-(u:User)
        RETURN u.login AS login, count(DISTINCT pr) AS prs
        ORDER BY prs DESC LIMIT 3""", files=files)

def rejected_targets(conn, issue_id):
    return {r["id"] for r in rows(conn, """
        MATCH (:Issue {id: $id})<-[:ABOUT]-(:Verdict {status: 'rejected'})-[:POINTS_TO]->(c:Issue)
        RETURN c.id AS id""", id=issue_id)}