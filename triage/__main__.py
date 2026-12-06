import argparse, datetime, json, os, pathlib, shutil
from .db import connect, ensure_pr_embeddings, rows, store_path, UPSERT_ISSUES, UPSERT_PRS
from .embed import embed, text_of
from . import agent, gh, retrieve

now = lambda: datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

def ref(id_, home):                             # real link only inside the home repo
    repo, n = id_.rsplit("#", 1)
    return f"#{n}" if repo == home else f"`{repo}#{n}`"

def user(login):                                # no pings unless asked for
    return f"@{login}" if os.environ.get("TRIAGE_MENTION") == "1" else f"`{login}`"

def _ensure_demo_store(store):
    store = store or "work/triage.rl"
    if not pathlib.Path(store).exists():        # keep the committed sample untouched
        pathlib.Path(store).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2("relate/relate_issues.rl", store)
    conn = connect(store, read_only=True)
    home = rows(conn, "MATCH (r:Repo) RETURN r.name AS name LIMIT 1")[0]["name"]
    conn.close()
    return store, home

def render(issue, d, cands, pr_cands, own, home):
    me = ref(issue["id"], home)
    head = {"duplicate": f"**Likely duplicate of {ref(d['target'], home)}**" if d["target"] else "",
            "related": "**Possibly related to earlier issues**",
            "new": "**No earlier issue looks like this one**"}[d["kind"]]
    out = ["### Triage", f"{head} (confidence {d['confidence']:.2f})", ""]
    if d["reason"]:
        out += [f"> {d['reason']}", ""]
    if cands:
        out.append("Issue evidence, read from the graph:")
        for c in cands:
            base = f"- {me} looks like {ref(c['id'], home)} ({c['state']})"
            if not c["evidence"]:
                out.append(base + ", which has no linked fix")
            for e in c["evidence"]:
                line = base
                if e["root"] != c["id"]:
                    line += f" → duplicate of {ref(e['root'], home)}"
                line += f" → fixed by PR {ref(e['pr'], home)}"
                if e["files"]:
                    line += " → touched " + ", ".join(f"`{f}`" for f in e["files"][:3])
                who = []
                if e["authors"]:
                    who.append("authored by " + ", ".join(map(user, e["authors"])))
                if e["reviewers"]:
                    who.append("reviewed by " + ", ".join(map(user, e["reviewers"][:3])))
                out.append(line + (" → " + "; ".join(who) if who else ""))
    if pr_cands:
        out += ["", "Related merged PRs (code-area routing):"]
        for p in pr_cands[:3]:
            line = f"- PR {ref(p['id'], home)}: {p['title']}"
            if p["files"]:
                line += " → touched " + ", ".join(f"`{f}`" for f in p["files"][:3])
            if p["authors"]:
                line += " → authored by " + ", ".join(map(user, p["authors"]))
            out.append(line)
    if own:
        assign_note = f" (recommended assignee: {user(d['assignee'])})" if d.get("assignee") else ""
        out += ["", f"Suggested owners{assign_note}: " +
                ", ".join(f"{user(o['login'])} ({o['prs']} PRs in these files)" for o in own)]
    out += ["", "<sub>Maintainers: reply `/triage accept` or `/triage reject`. "
                "Verdicts are stored in the `triage-store` branch.</sub>", "<!-- triage-bot -->"]
    return "\n".join(out)

def render_pr(pr, d, own, cochanged, overlap_prs, sim_prs, rel_issues, home):
    revs = ", ".join(map(user, d["reviewers"])) if d["reviewers"] else "none"
    assg = ", ".join(map(user, d["assignees"])) if d["assignees"] else "none"
    lbls = ", ".join(f"`{l}`" for l in d["labels"]) if d["labels"] else "none"
    out = ["### PR Triage",
           f"**Recommended reviewers:** {revs} | **Assignee:** {assg} | **Risk:** `{d['risk']}` | **Labels:** {lbls}", ""]
    if d["summary"]:
        out += [f"> {d['summary']}", ""]
    if own:
        out.append("Ownership evidence from the graph:")
        for o in own:
            via = "directory history" if o.get("via") == "directory" else f"{o['files_matched']} changed file(s)"
            prs = ", ".join(ref(p, home) for p in o.get("sample_prs", [])[:3])
            out.append(f"- {user(o['login'])}: {o['prs']} PRs across {via}" + (f" (e.g. {prs})" if prs else ""))
    if cochanged:
        out += ["", "Companion files often changed together (not in this PR):"]
        for c in cochanged:
            out.append(f"- `{c['path']}` (co-changed in {c['together']} PRs)")
    seen = set()
    past = []
    for p in overlap_prs:
        seen.add(p["id"])
        who = ", ".join(map(user, p["authors"])) if p.get("authors") else ""
        past.append(f"- PR {ref(p['id'], home)}: {p['title']} ({p['overlap']} shared files" +
                    (f", by {who}" if who else "") + ")")
    for p in sim_prs:
        if p["id"] not in seen:
            past.append(f"- PR {ref(p['id'], home)}: {p['title']} (semantic match {p['vec_score'] or 0:.2f})")
    if past:
        out += ["", "Related past PRs:"] + past[:5]
    if rel_issues:
        out += ["", "Related issues:"] + [
            f"- {ref(i['id'], home)} ({i['state']}): {i['title']} [via {i['via']}]" for i in rel_issues]
    out += ["", "<sub>Maintainers: reply `/triage accept` or `/triage reject`. "
                "Insights read from the `triage-store` graph.</sub>", "<!-- triage-bot -->"]
    return "\n".join(out)

def triage_one(issue, store, home, force=False):
    conn = connect(store)
    last = rows(conn, "MATCH (v:Verdict)-[:ABOUT]->(:Issue {id: $id}) "
                      "RETURN v.status AS s ORDER BY v.created DESC LIMIT 1", id=issue["id"])
    if last and last[0]["s"] in ("proposed", "accepted") and not force:
        conn.close()
        print(f"{issue['id']}: settled ({last[0]['s']}), skipping")
        return None
    ensure_pr_embeddings(conn)
    vec = embed([text_of(issue["title"], issue["body"])])[0]
    conn.execute(UPSERT_ISSUES, {"rows": [dict(
        id=issue["id"], repo=issue["repo"], number=issue["number"], title=issue["title"],
        body=(issue["body"] or "")[:4000], state="open", state_reason="",
        created=issue["created"], embedding=vec)]})
    cands = retrieve.candidates(conn, issue["id"], issue["title"], vec,
                                exclude=retrieve.rejected_targets(conn, issue["id"]))
    for c in cands:
        c["evidence"] = retrieve.evidence(conn, c["id"])
    pr_cands = retrieve.pr_candidates(conn, issue["title"], vec, k=4)
    files = sorted({f for c in cands for e in c["evidence"] for f in e["files"]}
                   | {f for p in pr_cands for f in p["files"]})
    own = retrieve.owners(conn, files, author=issue.get("author"))
    conn.close()                                # the agent's CLI opens the same file next

    d, transcript = agent.decide(issue, cands, store_path(store), pr_cands=pr_cands, own=own)
    comment = render(issue, d, cands, pr_cands, own, home)

    ts = now()
    vid = f"{issue['id']}@{ts}"
    ordered = sorted(cands, key=lambda c: c["id"] != d["target"])   # the chosen target gets rank 1
    conn = connect(store)
    conn.execute("""MATCH (i:Issue {id: $id})
                    CREATE (v:Verdict {id: $vid, kind:$kind, confidence: $conf, reason:$reason,
                                       model: $model, created:$ts, status: 'proposed'})-[:ABOUT]->(i)""",
                 dict(id=issue["id"], vid=vid, kind=d["kind"], conf=d["confidence"],
                      reason=d["reason"], model=d["model"], ts=ts))
    conn.execute("""UNWIND $targets AS t MATCH (v:Verdict {id:$vid}), (c:Issue {id: t.id})
                    CREATE (v)-[:POINTS_TO {rank: t.rank, rrf: t.rrf}]->(c)""",
                 dict(vid=vid, targets=[dict(id=c["id"], rank=i, rrf=c["rrf"]) for i, c in enumerate(ordered, 1)]))
    conn.execute("""UNWIND $owners AS o MATCH (v:Verdict {id:$vid}), (u:User {login: o.login})
                    CREATE (v)-[:SUGGESTS {prs: o.prs}]->(u)""", dict(vid=vid, owners=own))
    conn.close()

    pathlib.Path("runs").mkdir(exist_ok=True)
    pathlib.Path(f"runs/{issue['number']}.json").write_text(
        json.dumps(dict(issue=issue["id"], decision=d, pr_candidates=[p["id"] for p in pr_cands],
                        owners=own, transcript=transcript), indent=1))
    assigned = gh.assign_issue(issue["repo"], issue["number"],
                               assignees=[d["assignee"]] if d.get("assignee") else ())
    posted = gh.post_comment(issue["repo"], issue["number"], comment)
    status = "posted" if posted else "dry run, nothing posted"
    if assigned:
        status += f", assigned {d['assignee']}"
    print(f"\n----- {issue['id']} ({status}) -----\n{comment}\n")
    return comment

def triage_pr(pr, store, home, force=False):
    conn = connect(store)
    last = rows(conn, "MATCH (v:Verdict)-[:ABOUT]->(:PullRequest {id: $id}) "
                      "RETURN v.status AS s ORDER BY v.created DESC LIMIT 1", id=pr["id"])
    if last and last[0]["s"] in ("proposed", "accepted") and not force:
        conn.close()
        print(f"{pr['id']}: PR already triaged ({last[0]['s']}), skipping")
        return None
    ensure_pr_embeddings(conn)
    vec = embed([text_of(pr["title"], pr.get("body"))])[0]
    conn.execute(UPSERT_PRS, {"rows": [dict(
        id=pr["id"], repo=pr["repo"], number=pr["number"], title=pr["title"],
        body=(pr.get("body") or "")[:4000], merged=None, state="open", embedding=vec)]})
    files = pr.get("files") or []
    own = retrieve.owners(conn, files, author=pr.get("author"), limit=4)
    cochanged = retrieve.cochanged_files(conn, files, limit=5)
    overlap_prs = retrieve.overlapping_prs(conn, files, exclude_id=pr["id"], limit=4)
    sim_prs = retrieve.pr_candidates(conn, pr["title"], vec, k=4, exclude=(pr["id"],))
    rel_issues = retrieve.pr_related_issues(conn, [p["id"] for p in overlap_prs + sim_prs], pr["title"], vec, limit=4)
    conn.close()

    d, transcript = agent.decide_pr(pr, own, cochanged, overlap_prs, sim_prs, rel_issues, store_path(store))
    comment = render_pr(pr, d, own, cochanged, overlap_prs, sim_prs, rel_issues, home)

    ts = now()
    vid = f"pr:{pr['id']}@{ts}"
    conn = connect(store)
    conn.execute("""MATCH (p:PullRequest {id: $id})
                    CREATE (v:Verdict {id: $vid, kind: 'pr_triage', risk: $risk, reason: $summary,
                                       model: $model, created: $ts, status: 'proposed'})-[:ABOUT]->(p)""",
                 dict(id=pr["id"], vid=vid, risk=d["risk"], summary=d["summary"], model=d["model"], ts=ts))
    conn.execute("""UNWIND $owners AS o MATCH (v:Verdict {id:$vid}), (u:User {login: o.login})
                    CREATE (v)-[:SUGGESTS {prs: o.prs}]->(u)""", dict(vid=vid, owners=own))
    conn.close()

    pathlib.Path("runs").mkdir(exist_ok=True)
    pathlib.Path(f"runs/pr-{pr['number']}.json").write_text(
        json.dumps(dict(pr=pr["id"], decision=d, owners=own, cochanged=cochanged,
                        overlapping_prs=[p["id"] for p in overlap_prs],
                        similar_prs=[p["id"] for p in sim_prs],
                        related_issues=[i["id"] for i in rel_issues],
                        transcript=transcript), indent=1))
    assigned = gh.assign_pr(pr["repo"], pr["number"], reviewers=d["reviewers"],
                            assignees=d["assignees"], labels=d["labels"])
    posted = gh.post_comment(pr["repo"], pr["number"], comment)
    status = "posted" if posted else "dry run, nothing posted"
    if assigned:
        status += f", assigned {', '.join(d['assignees'] or d['reviewers'])}"
    print(f"\n----- {pr['id']} ({status}) -----\n{comment}\n")
    return comment

def sweep(store):
    home = os.environ["GITHUB_REPOSITORY"]
    for i in gh.open_issues(home):
        triage_one(dict(id=f"{home}#{i['number']}", repo=home, number=i["number"], title=i["title"],
                        body=i.get("body") or "", author=i["user"]["login"], created=i["created_at"]), store, home)

def pr_cmd(store, number=None):
    home = os.environ["GITHUB_REPOSITORY"]
    prs = [gh.pr_info(home, number)] if number else gh.open_prs(home)
    for p in prs:
        triage_pr(dict(id=f"{home}#{p['number']}", repo=home, number=p["number"], title=p["title"],
                       body=p.get("body") or "", author=p["user"]["login"],
                       files=p.get("files") or []), store, home)

def feedback(store, number):
    words = os.environ.get("COMMENT_BODY", "").split()
    if len(words) < 2 or words[1] not in ("accept", "reject"):
        return print("no feedback command found")
    home = os.environ["GITHUB_REPOSITORY"]
    iid, status = f"{home}#{number}", words[1] + "ed"
    conn = connect(store)
    hit = rows(conn, """MATCH (v:Verdict {status: 'proposed'})-[:ABOUT]->(n)
                        WHERE (n:Issue OR n:PullRequest) AND n.id = $id
                        SET v.status = $status, v.decided_by = $by, v.decided = $ts
                        WITH v OPTIONAL MATCH (v)-[:POINTS_TO {rank: 1}]->(c:Issue)
                        RETURN v.kind AS kind, c.id AS target""",
               id=iid, status=status, by=os.environ.get("COMMENT_AUTHOR", ""), ts=now())
    if status == "accepted" and hit and hit[0]["kind"] == "duplicate" and hit[0]["target"]:
        conn.execute("""MATCH (i:Issue {id: $id}), (c:Issue {id:$t})
                        MERGE (i)-[r:DUPLICATE_OF]->(c) SET r.source = 'triage-accepted'""",
                     dict(id=iid, t=hit[0]["target"]))
    conn.close()
    print(f"{iid}: verdict {status}" if hit else f"{iid}: no open verdict")

def demo(store):
    store, home = _ensure_demo_store(store)
    issue = json.loads(pathlib.Path("sample/new_issue.json").read_text())
    issue.update(id="demo/new#1", repo="demo/new", number=1, created=now())
    triage_one(issue, store, home, force=True)

def demo_pr(store):
    store, home = _ensure_demo_store(store)
    pr = json.loads(pathlib.Path("sample/new_pr.json").read_text())
    pr.update(id="demo/new#42", repo="demo/new", number=42)
    triage_pr(pr, store, home, force=True)

def main():
    ap = argparse.ArgumentParser(prog="triage")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("ingest"); s.add_argument("repo")
    s.add_argument("--max-issues", type=int, default=1500); s.add_argument("--max-prs", type=int, default=1500)
    sub.add_parser("demo"); sub.add_parser("demo-pr"); sub.add_parser("sweep")
    s = sub.add_parser("pr"); s.add_argument("--number", type=int)
    s = sub.add_parser("feedback"); s.add_argument("--number", type=int, required=True)
    s = sub.add_parser("eval"); s.add_argument("--k", type=int, default=5)
    for p in sub.choices.values():
        p.add_argument("--store")
    a = ap.parse_args()
    if a.cmd == "ingest":
        from .ingest import ingest
        ingest(a.repo, a.store, a.max_issues, a.max_prs)
    elif a.cmd == "eval":
        from .evaluate import evaluate
        evaluate(a.store, a.k)
    elif a.cmd == "demo": demo(a.store)
    elif a.cmd == "demo-pr": demo_pr(a.store)
    elif a.cmd == "sweep": sweep(a.store)
    elif a.cmd == "pr": pr_cmd(a.store, a.number)
    elif a.cmd == "feedback": feedback(a.store, a.number)

if __name__ == "__main__":
    main()
