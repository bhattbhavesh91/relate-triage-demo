import os, requests

API = "https://api.github.com"
DENY = {"relatedb/relate"}          # never post or assign here, whatever the config says

def _headers():
    h = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        h["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    return h

def _can_write(repo):
    return (os.environ.get("TRIAGE_POST") == "1"
            and repo not in DENY
            and repo == os.environ.get("GITHUB_REPOSITORY"))

def graphql(query, **variables):
    if not os.environ.get("GITHUB_TOKEN"):
        raise SystemExit("ingest needs GITHUB_TOKEN (GraphQL has no anonymous access)")
    r = requests.post(f"{API}/graphql", json={"query": query, "variables": variables},
                      headers=_headers(), timeout=60)
    r.raise_for_status()
    data = r.json()
    if data.get("errors"):
        raise RuntimeError(data["errors"])
    return data["data"]

def open_issues(repo, n=20):
    r = requests.get(f"{API}/repos/{repo}/issues", headers=_headers(), timeout=30,
                     params={"state": "open", "sort": "created", "direction": "desc", "per_page": n})
    r.raise_for_status()
    return [i for i in r.json() if "pull_request" not in i]

def pr_files(repo, number):
    r = requests.get(f"{API}/repos/{repo}/pulls/{number}/files", headers=_headers(), timeout=30,
                     params={"per_page": 100})
    r.raise_for_status()
    return [f["filename"] for f in r.json()]

def open_prs(repo, n=20):
    r = requests.get(f"{API}/repos/{repo}/pulls", headers=_headers(), timeout=30,
                     params={"state": "open", "sort": "created", "direction": "desc", "per_page": n})
    r.raise_for_status()
    prs = r.json()
    for p in prs:
        p["files"] = pr_files(repo, p["number"])
    return prs

def pr_info(repo, number):
    r = requests.get(f"{API}/repos/{repo}/pulls/{number}", headers=_headers(), timeout=30)
    r.raise_for_status()
    p = r.json()
    p["files"] = pr_files(repo, number)
    return p

def post_comment(repo, number, body):
    """Posts only when explicitly enabled AND the target is the repo this workflow runs in."""
    if not _can_write(repo):
        return False
    r = requests.post(f"{API}/repos/{repo}/issues/{number}/comments",
                      json={"body": body}, headers=_headers(), timeout=30)
    r.raise_for_status()
    return True

def _post_ok(url, payload):
    r = requests.post(url, json=payload, headers=_headers(), timeout=30)
    if r.status_code == 422:
        return False
    r.raise_for_status()
    return True

def _assign_common(repo, number, assignees=(), labels=()):
    assg = [u for u in dict.fromkeys(assignees) if u]
    lbls = [l for l in dict.fromkeys(labels) if l]
    ok = False
    if assg:
        ok |= _post_ok(f"{API}/repos/{repo}/issues/{number}/assignees", {"assignees": assg})
    if lbls:
        ok |= _post_ok(f"{API}/repos/{repo}/issues/{number}/labels", {"labels": lbls})
    return ok

def assign_pr(repo, number, reviewers=(), assignees=(), labels=()):
    """Requests PR reviewers and sets assignees/labels when write mode is enabled."""
    if not _can_write(repo):
        return False
    revs = [u for u in dict.fromkeys(reviewers) if u]
    ok = False
    if revs:
        ok |= _post_ok(f"{API}/repos/{repo}/pulls/{number}/requested_reviewers", {"reviewers": revs})
    ok |= _assign_common(repo, number, assignees=assignees, labels=labels)
    return bool(ok)

def assign_issue(repo, number, assignees=(), labels=()):
    """Sets issue assignees and optional labels when write mode is enabled."""
    if not _can_write(repo):
        return False
    return bool(_assign_common(repo, number, assignees=assignees, labels=labels))
