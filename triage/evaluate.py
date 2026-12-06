import json, pathlib
from .db import connect, rows
from .embed import embed, text_of
from .retrieve import candidates, owners

def _eval_duplicates(conn, k):
    pairs = rows(conn, """
        MATCH (d:Issue)-[r:DUPLICATE_OF]->(c:Issue)
        WHERE r.source <> 'triage-accepted' AND c.created < d.created
        RETURN d.id AS id, d.title AS title, d.body AS body, d.created AS created, c.id AS canon""")
    if not pairs:
        print("duplicates: skipped (0 historical DUPLICATE_OF pairs in store)")
        return None
    vecs = embed(text_of(p["title"], p["body"]) for p in pairs)
    out = {"pairs": len(pairs), "k": k}
    print(f"### Duplicate Retrieval (n = {len(pairs)})\n| mode | recall@1 | recall@{k} | MRR |\n|---|---|---|---|")
    for mode in ("fulltext", "vector", "hybrid"):
        r1 = rk = mrr = 0.0
        for p, vec in zip(pairs, vecs):
            got = [c["id"] for c in candidates(conn, p["id"], p["title"], vec, k=k, mode=mode, before=p["created"])]
            if p["canon"] in got:
                rank = got.index(p["canon"]) + 1
                rk += 1; mrr += 1 / rank; r1 += rank == 1
        n = len(pairs)
        out[mode] = {"recall@1": r1 / n, f"recall@{k}": rk / n, "mrr": mrr / n}
        print(f"| {mode} | {r1/n:.2f} | {rk/n:.2f} | {mrr/n:.2f} |")
    return out

def _eval_pr_owners(conn, k=3, limit=100):
    prs = rows(conn, """
        MATCH (p:PullRequest)-[:TOUCHES]->(f:File), (u:User)-[:AUTHORED|REVIEWED]->(p)
        WHERE p.merged IS NOT NULL
        RETURN p.id AS id, p.merged AS merged,
               collect(DISTINCT f.path) AS files, collect(DISTINCT u.login) AS expected
        ORDER BY p.merged DESC LIMIT $limit""", limit=limit)
    prs = [p for p in prs if p["files"] and p["expected"]]
    if not prs:
        print("pr_owners: skipped (no merged PRs with files and users in store)")
        return None
    h1 = hk = mrr = 0.0
    for p in prs:
        got = [o["login"] for o in owners(conn, p["files"][:50], before=p["merged"], limit=k)]
        exp = set(p["expected"])
        hit_ranks = [i for i, login in enumerate(got, 1) if login in exp]
        if hit_ranks:
            best = hit_ranks[0]
            hk += 1; mrr += 1 / best; h1 += best == 1
    n = len(prs)
    out = {"prs": n, "k": k, "hit@1": h1 / n, f"hit@{k}": hk / n, "mrr": mrr / n}
    print(f"\n### PR Owner Routing Backtest (n = {n})\n| metric | value |\n|---|---|\n"
          f"| hit@1 | {h1/n:.2f} |\n| hit@{k} | {hk/n:.2f} |\n| MRR | {mrr/n:.2f} |")
    return out

def evaluate(store=None, k=5):
    conn = connect(store, read_only=True)
    dup_res = _eval_duplicates(conn, k)
    pr_res = _eval_pr_owners(conn, k=min(k, 3))
    conn.close()
    if dup_res is None and pr_res is None:
        raise SystemExit("no usable duplicate pairs or merged PRs in this store")
    results = {**(dup_res or {}), "pr_owners": pr_res}
    pathlib.Path("eval").mkdir(exist_ok=True)
    pathlib.Path("eval/results.json").write_text(json.dumps(results, indent=1))
