import pathlib, re
from .db import rows

STOP = {"the", "and", "for", "with", "when", "not", "does", "from", "this", "that", "are", "can", "bug", "error", "issue"}

def ft_query(title):
    """Relate's full-text parser wants plain terms only: no grouping, ranges or modifiers."""
    words = dict.fromkeys(w.lower() for w in re.findall(r"[A-Za-z0-9]{3,}", title))
    return " ".join([w for w in words if w not in STOP][:12])

def _search(conn, label, kind, index, param, k, time_prop="created"):
    return rows(conn, f"""
        MATCH (n:{label}) SEARCH n IN ({kind} INDEX {index} FOR $p LIMIT {int(k)}) SCORE AS score
        RETURN n.id AS id, n.title AS title, coalesce(n.state, 'merged') AS state,
               n.{time_prop} AS {time_prop}, score""", p=param)

def _fuse(lists, exclude, before, time_prop, k, filter_fn=None):
    out = {}
    for name, hits in lists.items():
        filtered = []
        for h in hits:
            if h["id"] in exclude:
                continue
            if before is not None and (not h.get(time_prop) or h[time_prop] >= before):
                continue
            if filter_fn and not filter_fn(h):
                continue
            filtered.append(h)
        for rank, h in enumerate(filtered, 1):
            c = out.setdefault(h["id"], {**h, "ft_rank": None, "vec_rank": None, "vec_score": None, "rrf": 0.0})
            c[f"{name}_rank"] = rank
            c["rrf"] += 1.0 / (60 + rank)
            if name == "vec":
                c["vec_score"] = h["score"]
    return sorted(out.values(), key=lambda c: -c["rrf"])[:k]

def candidates(conn, issue_id, title, vec, k=5, mode="hybrid", before=None, exclude=()):
    """Full-text and vector search over issues, fused by reciprocal rank."""
    lists = {}
    q = ft_query(title)
    if mode in ("hybrid", "fulltext") and q:
        lists["ft"] = _search(conn, "Issue", "FULLTEXT", "issue_text", q, 30, "created")
    if mode in ("hybrid", "vector"):
        lists["vec"] = _search(conn, "Issue", "VECTOR", "issue_embedding", vec, 30, "created")
    return _fuse(lists, set(exclude) | {issue_id}, before, "created", k)

def pr_candidates(conn, title, vec, k=5, mode="hybrid", before=None, exclude=()):
    """Full-text and vector search over merged PRs, enriched with touched files and authors."""
    lists = {}
    q = ft_query(title)
    try:
        if mode in ("hybrid", "fulltext") and q:
            lists["ft"] = _search(conn, "PullRequest", "FULLTEXT", "pr_text", q, 30, "merged")
        if mode in ("hybrid", "vector"):
            lists["vec"] = _search(conn, "PullRequest", "VECTOR", "pr_embedding", vec, 30, "merged")
    except Exception:
        return []
    hits = _fuse(lists, set(exclude), before, "merged", k, filter_fn=lambda h: h.get("merged"))
    if not hits:
        return []
    meta = {r["id"]: r for r in rows(conn, """
        UNWIND $ids AS pid
        MATCH (p:PullRequest {id: pid})
        OPTIONAL MATCH (p)-[:TOUCHES]->(f:File)
        OPTIONAL MATCH (a:User)-[:AUTHORED]->(p)
        OPTIONAL MATCH (r:User)-[:REVIEWED]->(p)
        RETURN p.id AS id, collect(DISTINCT f.path) AS files,
               collect(DISTINCT a.login) AS authors, collect(DISTINCT r.login) AS reviewers""",
        ids=[h["id"] for h in hits])}
    for h in hits:
        m = meta.get(h["id"], {})
        h["files"] = m.get("files", [])
        h["authors"] = m.get("authors", [])
        h["reviewers"] = m.get("reviewers", [])
    return hits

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

def owners(conn, files, author=None, before=None, limit=3):
    """Rank subsystem owners by file overlap, PR count, and recency, with directory fallback."""
    if not files:
        return []
    bf = "AND pr.merged < $before" if before else ""
    au = "AND u.login <> $author" if author else ""
    hits = rows(conn, f"""
        UNWIND $files AS path
        MATCH (:File {{path: path}})<-[:TOUCHES]-(pr:PullRequest)<-[:AUTHORED|REVIEWED]-(u:User)
        WHERE pr.merged IS NOT NULL {bf} {au}
        RETURN u.login AS login, count(DISTINCT pr) AS prs, count(DISTINCT path) AS files_matched,
               max(pr.merged) AS latest, collect(DISTINCT pr.id)[0..3] AS sample_prs
        ORDER BY files_matched DESC, prs DESC, latest DESC LIMIT $limit""",
        files=files, author=author, before=before, limit=limit)
    for h in hits:
        h["via"] = "files"
    if len(hits) >= limit:
        return hits
    dirs = sorted({str(pathlib.PurePosixPath(f).parent) + "/" for f in files if "/" in f})
    if not dirs:
        return hits
    seen = {h["login"] for h in hits}
    extra = rows(conn, f"""
        UNWIND $dirs AS prefix
        MATCH (f:File)<-[:TOUCHES]-(pr:PullRequest)<-[:AUTHORED|REVIEWED]-(u:User)
        WHERE f.path STARTS WITH prefix AND pr.merged IS NOT NULL {bf} {au}
        RETURN u.login AS login, count(DISTINCT pr) AS prs, count(DISTINCT f.path) AS files_matched,
               max(pr.merged) AS latest, collect(DISTINCT pr.id)[0..3] AS sample_prs
        ORDER BY prs DESC, latest DESC LIMIT $limit""",
        dirs=dirs, author=author, before=before, limit=limit + len(seen))
    for h in extra:
        if h["login"] not in seen:
            h["via"] = "directory"
            hits.append(h)
            seen.add(h["login"])
            if len(hits) >= limit:
                break
    return hits

def cochanged_files(conn, files, before=None, limit=5):
    """Companion files frequently modified alongside the PR's files in focused past PRs."""
    if not files:
        return []
    bf = "AND pr.merged < $before" if before else ""
    return rows(conn, f"""
        UNWIND $files AS path
        MATCH (:File {{path: path}})<-[:TOUCHES]-(pr:PullRequest)
        WHERE pr.merged IS NOT NULL {bf}
        WITH DISTINCT pr
        MATCH (pr)-[:TOUCHES]->(all_f:File)
        WITH pr, count(DISTINCT all_f) AS nf
        WHERE nf <= 20
        MATCH (pr)-[:TOUCHES]->(other:File)
        WHERE NOT other.path IN $files
        WITH other.path AS path, count(DISTINCT pr) AS together, max(pr.merged) AS latest
        WHERE together >= 2
        RETURN path, together, latest
        ORDER BY together DESC, latest DESC LIMIT $limit""",
        files=files, before=before, limit=limit)

def overlapping_prs(conn, files, exclude_id=None, before=None, limit=5):
    """Past merged PRs touching the greatest number of the same files."""
    if not files:
        return []
    bf = "AND pr.merged < $before" if before else ""
    ex = "AND pr.id <> $exclude" if exclude_id else ""
    return rows(conn, f"""
        UNWIND $files AS path
        MATCH (f:File {{path: path}})<-[:TOUCHES]-(pr:PullRequest)
        WHERE pr.merged IS NOT NULL {bf} {ex}
        WITH pr, collect(DISTINCT f.path) AS shared_files
        OPTIONAL MATCH (a:User)-[:AUTHORED]->(pr)
        RETURN pr.id AS id, pr.title AS title, pr.merged AS merged,
               size(shared_files) AS overlap, shared_files,
               collect(DISTINCT a.login) AS authors
        ORDER BY overlap DESC, pr.merged DESC LIMIT $limit""",
        files=files, exclude=exclude_id, before=before, limit=limit)

def pr_related_issues(conn, pr_ids, title, vec, limit=5):
    """Issues linked from overlapping/similar PRs plus top hybrid-matched issues."""
    linked = {}
    if pr_ids:
        for r in rows(conn, """
            UNWIND $ids AS pid
            MATCH (p:PullRequest {id: pid})-[rel:FIXES|MENTIONS]->(i:Issue)
            RETURN i.id AS id, i.title AS title, i.state AS state,
                   type(rel) AS via, p.id AS via_pr LIMIT $limit""", ids=pr_ids, limit=limit):
            linked[r["id"]] = r
    for c in candidates(conn, "", title, vec, k=limit):
        if c["id"] not in linked and ((c["vec_score"] or 0) >= 0.78 or (c["ft_rank"] is not None and (c["vec_score"] or 0) >= 0.70)):
            linked[c["id"]] = {"id": c["id"], "title": c["title"], "state": c["state"],
                               "via": "similar", "score": c["vec_score"]}
    return list(linked.values())[:limit]

def rejected_targets(conn, issue_id):
    return {r["id"] for r in rows(conn, """
        MATCH (:Issue {id: $id})<-[:ABOUT]-(:Verdict {status: 'rejected'})-[:POINTS_TO]->(c:Issue)
        RETURN c.id AS id""", id=issue_id)}
