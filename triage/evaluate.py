import json, pathlib
from .db import connect, rows
from .embed import embed, text_of
from .retrieve import candidates

def evaluate(store=None, k=5):
    conn = connect(store, read_only=True)
    pairs = rows(conn, """
        MATCH (d:Issue)-[r:DUPLICATE_OF]->(c:Issue)
        WHERE r.source <> 'triage-accepted' AND c.created < d.created
        RETURN d.id AS id, d.title AS title, d.body AS body, d.created AS created, c.id AS canon""")
    if not pairs:
        raise SystemExit("no usable duplicate pairs in this store")
    vecs = embed(text_of(p["title"], p["body"]) for p in pairs)
    results = {"pairs": len(pairs), "k": k}
    print(f"| mode | recall@1 | recall@{k} | MRR | (n = {len(pairs)})\n|---|---|---|---|")
    for mode in ("fulltext", "vector", "hybrid"):
        r1 = rk = mrr = 0.0
        for p, vec in zip(pairs, vecs):
            got = [c["id"] for c in candidates(conn, p["id"], p["title"], vec, k=k, mode=mode, before=p["created"])]
            if p["canon"] in got:
                rank = got.index(p["canon"]) + 1
                rk += 1; mrr += 1 / rank; r1 += rank == 1
        n = len(pairs)
        results[mode] = {"recall@1": r1 / n, f"recall@{k}": rk / n, "mrr": mrr / n}
        print(f"| {mode} | {r1/n:.2f} | {rk/n:.2f} | {mrr/n:.2f} |")
    conn.close()
    pathlib.Path("eval").mkdir(exist_ok=True)
    pathlib.Path("eval/results.json").write_text(json.dumps(results, indent=1))