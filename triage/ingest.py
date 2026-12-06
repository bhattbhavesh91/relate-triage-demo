import re
from .db import connect, UPSERT_ISSUES, UPSERT_PRS
from .embed import embed, text_of
from .gh import graphql

ISSUES_Q = """
query($owner:String!, $name:String!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    issues(first:50, after:$cursor, orderBy:{field:CREATED_AT, direction:DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title body state stateReason createdAt
        author { __typename login }
        labels(first:10) { nodes { name } }
        timelineItems(first:10, itemTypes:[MARKED_AS_DUPLICATE_EVENT]) {
          nodes { ... on MarkedAsDuplicateEvent {
            isCrossRepository
            canonical { ... on Issue { number } }
            duplicate { ... on Issue { number } } } }
        }
        comments(first:20) { nodes { body authorAssociation } }
      }
    }
  }
}"""

PRS_Q = """
query($owner:String!, $name:String!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    pullRequests(first:25, after:$cursor, states:[MERGED], orderBy:{field:CREATED_AT, direction:DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title body mergedAt
        author { __typename login }
        reviews(first:20) { nodes { author { __typename login } } }
        files(first:50) { nodes { path } }
        closingIssuesReferences(first:10) { nodes { number repository { nameWithOwner } } }
      }
    }
  }
}"""

DUP_RE = re.compile(r"(?im)^\s*duplicate of\s+#(\d+)")
FIX_RE = re.compile(r"(?i)\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?)\s+#(\d+)")
REF_RE = re.compile(r"(?<![\w/])#(\d+)\b")
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}

def _login(actor):                              # drops bots and deleted accounts
    return actor["login"] if actor and actor.get("__typename") == "User" else None

def _pages(query, key, owner, name, limit):
    cursor, seen = None, 0
    while seen < limit:
        page = graphql(query, owner=owner, name=name, cursor=cursor)["repository"][key]
        yield page["nodes"]
        seen += len(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            return
        cursor = page["pageInfo"]["endCursor"]

def ingest(repo, store=None, max_issues=1500, max_prs=1500):
    owner, name = repo.split("/")
    iid = lambda n: f"{repo}#{n}"
    conn = connect(store)
    pairs, mentions, n_issues, n_prs = [], [], 0, 0

    for nodes in _pages(ISSUES_Q, "issues", owner, name, max_issues):
        vecs = embed(text_of(x["title"], x["body"]) for x in nodes)
        batch = []
        for x, vec in zip(nodes, vecs):
            me = iid(x["number"])
            batch.append(dict(
                id=me, repo=repo, number=x["number"], title=x["title"], body=(x["body"] or "")[:4000],
                state=x["state"].lower(), state_reason=(x.get("stateReason") or "").lower(),
                created=x["createdAt"], author=_login(x["author"]),
                labels=[l["name"] for l in x["labels"]["nodes"]], embedding=vec))
            for ev in x["timelineItems"]["nodes"]:          # may sit on either issue; the pair is explicit
                canon = (ev.get("canonical") or {}).get("number")
                dup = (ev.get("duplicate") or {}).get("number")
                if canon and dup and not ev.get("isCrossRepository"):
                    pairs.append(dict(dup=iid(dup), canon=iid(canon), source="event"))
            for cm in x["comments"]["nodes"]:
                m = DUP_RE.search(cm["body"] or "")
                if m and cm["authorAssociation"] in TRUSTED:
                    pairs.append(dict(dup=me, canon=iid(int(m.group(1))), source="comment"))
            mentions += [dict(a=me, b=iid(int(n))) for n in set(REF_RE.findall(x["body"] or ""))]
        conn.execute(UPSERT_ISSUES, {"rows": batch})
        conn.execute("""UNWIND $rows AS r WITH r WHERE r.author IS NOT NULL
                        MATCH (i:Issue {id: r.id}) MERGE (u:User {login: r.author})
                        MERGE (u)-[:OPENED]->(i)""", {"rows": batch})
        conn.execute("""UNWIND $rows AS r MATCH (i:Issue {id: r.id})
                        UNWIND r.labels AS name MERGE (l:Label {name: name})
                        MERGE (i)-[:HAS_LABEL]->(l)""", {"rows": batch})
        n_issues += len(batch)
        print(f"issues: {n_issues}", flush=True)

    for nodes in _pages(PRS_Q, "pullRequests", owner, name, max_prs):
        vecs = embed(text_of(x["title"], x.get("body")) for x in nodes)
        batch = []
        for x, vec in zip(nodes, vecs):
            author = _login(x["author"])
            reviewers = {_login(r["author"]) for r in x["reviews"]["nodes"]} - {None, author}
            fixes = {iid(c["number"]) for c in x["closingIssuesReferences"]["nodes"]
                     if c["repository"]["nameWithOwner"] == repo}
            fixes |= {iid(int(n)) for n in FIX_RE.findall(x["body"] or "")}
            batch.append(dict(id=iid(x["number"]), repo=repo, number=x["number"], title=x["title"],
                              body=(x.get("body") or "")[:4000], merged=x["mergedAt"], state="merged",
                              embedding=vec, authors=[author] if author else [],
                              reviewers=sorted(reviewers), fixes=sorted(fixes),
                              files=[f["path"] for f in (x["files"] or {}).get("nodes") or []]))
        conn.execute(UPSERT_PRS, {"rows": batch})
        conn.execute("""
            UNWIND $rows AS r
            MATCH (p:PullRequest {id: r.id})
            FOREACH (path IN r.files | MERGE (f:File {path: path}) MERGE (p)-[:TOUCHES]->(f))
            FOREACH (l IN r.authors | MERGE (u:User {login: l}) MERGE (u)-[:AUTHORED]->(p))
            FOREACH (l IN r.reviewers | MERGE (u:User {login: l}) MERGE (u)-[:REVIEWED]->(p))
            """, {"rows": batch})
        conn.execute("""UNWIND $rows AS r MATCH (p:PullRequest {id: r.id})
                        UNWIND r.fixes AS target MATCH (i:Issue {id: target})
                        MERGE (p)-[:FIXES]->(i)""", {"rows": batch})
        n_prs += len(batch)
        print(f"pull requests: {n_prs}", flush=True)

    conn.execute("""UNWIND $pairs AS p
                    MATCH (d:Issue {id: p.dup}), (c:Issue {id: p.canon})
                    WHERE d.state = 'closed' AND d.id <> c.id
                    MERGE (d)-[r:DUPLICATE_OF]->(c) SET r.source = p.source""", {"pairs": pairs})
    conn.execute("""UNWIND $m AS m MATCH (a:Issue {id: m.a}), (b:Issue {id: m.b})
                    WHERE a.id <> b.id MERGE (a)-[:MENTIONS]->(b)""", {"m": mentions})
    conn.execute("MERGE (r:Repo {name: $repo}) SET r.issues = $i, r.prs = $p", {"repo": repo, "i": n_issues, "p": n_prs})
    dups = conn.execute("MATCH ()-[r:DUPLICATE_OF]->() RETURN count(r) AS n").single().n
    fixes = conn.execute("MATCH ()-[r:FIXES]->() RETURN count(r) AS n").single().n
    print(f"done: {n_issues} issues, {n_prs} PRs, {dups} DUPLICATE_OF, {fixes} FIXES")
    conn.close()