import os, requests

API = "https://api.github.com"
DENY = {"relatedb/relate"}          # never post here, whatever the config says

def _headers():
    h = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        h["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    return h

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

def post_comment(repo, number, body):
    """Posts only when explicitly enabled AND the target is the repo this workflow runs in."""
    if os.environ.get("TRIAGE_POST") != "1" or repo in DENY or repo != os.environ.get("GITHUB_REPOSITORY"):
        return False
    r = requests.post(f"{API}/repos/{repo}/issues/{number}/comments",
                      json={"body": body}, headers=_headers(), timeout=30)
    r.raise_for_status()
    return True