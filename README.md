# Triage - Graph-Native PR & Issue Routing Agent

> **New PR or issue in → reviewers assigned, companion files flagged, past PRs & duplicates linked, and code owners routed — every claim backed by a verifiable path in a single-file [Relate](https://relatedb.ai) graph.**

Most triage bots stop at vector similarity (*"this issue sounds like #1276"*). When a repo has **few marked duplicates**—for example, `relatedb/relate` has **800 merged PRs** and **3,433 files**, but **0** historical `DUPLICATE_OF` edges in our snapshot—a duplicate-only bot has nothing useful to say.

**Triage** turns the entire repository history (`Issue` ↔ `PullRequest` ↔ `File` ↔ `User`) into an embedded **Relate** graph stored as a single `.rl` file. Every new PR or issue traverses real code-ownership, co-change history, and hybrid full-text + vector indexes inside one database engine—with zero external infrastructure to host.

---

## Why Relate Makes This Possible

| Challenge for an AI Triage Bot | How **Relate** (`relate-db` v1.5.0) Solves It |
|---|---|
| **Serverless CI execution** | **"SQLite for graphs"**: runs in-process in Python and persists to a single `.rl` file committed to a `triage-store` branch. No Neo4j cluster, no Docker sidecar, no hosting bill. |
| **Semantic + exact + structural retrieval** | **Hybrid search + graph traversal in one Cypher engine**: combines BM25 `FULLTEXT` indexes, 384-d cosine `VECTOR` indexes (`SEARCH ... IN (...)`), and multi-hop Cypher traversals in the same store. |
| **Safe LLM tool use** | **Read-only agent mode**: the Gemini agent inspects the live graph via `relate --read-only --mode envelope`, getting structured validation errors (`exit_code = 6`) it can self-correct without risking writes. |
| **Portable auditability** | Anyone can download `triage.rl`, open it locally with the `relate` CLI, and inspect every `Verdict`, `POINTS_TO`, and `SUGGESTS` edge. |

---

## What It Does

### 1. PR Auto-Assignment & Co-Change Graph Insights (`demo-pr` / `pr`)
When a pull request opens or updates:
1. **Reviewer & Assignee Scoring:** Traverses `(:File)<-[:TOUCHES]-(:PullRequest)<-[:AUTHORED|REVIEWED]-(:User)` weighted by matched file breadth, PR count, and merge recency (with automatic parent-directory fallback for brand-new files), always excluding the PR author.
2. **Co-Change / Forgotten Companion Files:** Finds files frequently modified alongside the PR's changed files in focused merged PRs (`<= 20` files) that are **not** in the current diff (e.g., sibling modules, integration tests, docs).
3. **Related Past PRs & Issues:** Combines direct file-overlap PRs with hybrid (`pr_text` + `pr_embedding`) semantic matches, then follows `FIXES` and `MENTIONS` edges to surface related issues.
4. **LLM Synthesis + Safe Auto-Assign:** Uses `gemini-3.0-flash` (with an offline deterministic heuristic fallback) to assess risk (`low`/`medium`/`high`), suggest labels, summarize the graph evidence, and optionally request GitHub reviewers & assignees.

### 2. PR-Backed Issue Routing (`demo` / `sweep`)
When an issue opens (even with **0** duplicates in the repo):
1. Runs Reciprocal Rank Fusion (RRF) across `issue_text` (full-text) and `issue_embedding` (vector) indexes, excluding targets previously rejected by maintainers.
2. Traverses quantified duplicate chains (`[:DUPLICATE_OF]->{0,5}`) to fixing PRs (`[:FIXES]`), touched files, and authors/reviewers.
3. **Routes through merged PRs (`pr_text` + `pr_embedding`)** so non-duplicate issues still surface relevant historical PRs, likely code files, and a recommended assignee.
4. Captures maintainer `/triage accept` and `/triage reject` commands as `Verdict` nodes in the graph (and adds `DUPLICATE_OF` edges on accepted duplicates).

---

## Graph Schema & Architecture

```mermaid
flowchart LR
    U["User"] -->|OPENED| I["Issue"]
    U -->|AUTHORED / REVIEWED| PR["PullRequest"]
    PR -->|FIXES| I
    PR -->|TOUCHES| F["File"]
    I -->|DUPLICATE_OF / MENTIONS| I
    I -->|HAS_LABEL| L["Label"]
    V["Verdict"] -->|ABOUT| I
    V -->|ABOUT| PR
    V -->|POINTS_TO| I
    V -->|SUGGESTS| U
```

- **Vector & Full-Text Indexes:** `issue_text` & `issue_embedding` on `Issue`; `pr_text` & `pr_embedding` on `PullRequest` (`BAAI/bge-small-en-v1.5`, 384 dims, cosine).
- **Uniqueness Constraints:** Enforced on `Issue.id`, `PullRequest.id`, `User.login`, `File.path`, and `Label.name`.

---

## Quickstart: Run Locally in 2 Minutes (No API Keys Required)

This repo ships a real graph snapshot of `relatedb/relate` at [relate/relate_issues.rl](file:///Users/bhaveshbhatt/Downloads/triage/relate/relate_issues.rl) (**800 PRs**, **3,433 files**, **73 issues**, **28 users**).

```bash
pip install -r requirements.txt

# 1. Issue triage demo (with PR-backed code-area routing)
python3 -m triage demo

# 2. PR auto-assignment & co-change insights demo
python3 -m triage demo-pr

# 3. Evaluate owner-routing accuracy across 100 historical PRs
python3 -m triage eval --store relate/relate_issues.rl
```

Optional: enable LLM graph reasoning with Gemini + read-only Cypher tool calls by installing the [Relate CLI](https://relatedb.ai) and setting `GEMINI_API_KEY`:

```bash
curl -sSfL https://relatedb.ai/install.sh | bash
export GEMINI_API_KEY="your-key"
python3 -m triage demo-pr
```

---

## Sample Output (`python3 -m triage demo-pr`)

Running against [sample/new_pr.json](file:///Users/bhaveshbhatt/Downloads/triage/sample/new_pr.json) on the `relatedb/relate` graph:

```markdown
### PR Triage
**Recommended reviewers:** `jexp`, `oskarhane` | **Assignee:** `jexp` | **Risk:** `high` | **Labels:** `enhancement`

> Top owner jexp has 29 PRs in these files. relate/relate-executor/src/exec/mod.rs often changes alongside (6 PRs)

Ownership evidence from the graph:
- `jexp`: 29 PRs across 3 changed file(s) (e.g. #1330, #440, #476)
- `oskarhane`: 7 PRs across 1 changed file(s) (e.g. #764, #784, #914)
- `akollegger`: 2 PRs across directory history (e.g. #1162, #1233)

Companion files often changed together (not in this PR):
- `relate/relate-executor/src/exec/mod.rs` (co-changed in 6 PRs)
- `relate/relate-core/src/lib.rs` (co-changed in 3 PRs)
- `relate/relate/tests/integration/main.rs` (co-changed in 3 PRs)

Related past PRs:
- PR #1330: feat(executor): parallel morsel-driven execution over read-only snapshots (ADR-0791) (3 shared files, by `jexp`)
- PR #1320: perf(executor): delete the packed f32 vector matrix (ADR-0786) (2 shared files, by `jexp`)
- PR #1018: feat(executor): composable morsel aggregate sink and retirement of agg_fold (ADR-0730) (semantic match 0.89)
```

---

## Evaluation Results

Tested on [relate/relate_issues.rl](file:///Users/bhaveshbhatt/Downloads/triage/relate/relate_issues.rl) (`relatedb/relate`, `n = 100` most recent merged PRs, strictly holding out all edges at or after each PR's `merged` timestamp):

| Metric | Value | Meaning |
|---|---|---|
| **hit@1** | **0.77** | Top-1 graph recommendation matches the actual PR author/reviewer 77% of the time |
| **hit@3** | **0.99** | Top-3 recommendations include the actual owner 99% of the time |
| **MRR** | **0.88** | Mean Reciprocal Rank across held-out PRs (`0.878`) |

Reproduce anytime (results saved to [eval/results.json](file:///Users/bhaveshbhatt/Downloads/triage/eval/results.json)):

```bash
python3 -m triage eval --store relate/relate_issues.rl
```

---

## CLI Reference

| Command | Purpose |
|---|---|
| `python3 -m triage ingest <owner/repo>` | Fetch issues & merged PRs via GitHub GraphQL into a `.rl` store (`--max-issues`, `--max-prs`) |
| `python3 -m triage demo` | Triage [sample/new_issue.json](file:///Users/bhaveshbhatt/Downloads/triage/sample/new_issue.json) against a copy of `relate_issues.rl` |
| `python3 -m triage demo-pr` | Triage [sample/new_pr.json](file:///Users/bhaveshbhatt/Downloads/triage/sample/new_pr.json) against a copy of `relate_issues.rl` |
| `python3 -m triage sweep` | Triage all open issues in `GITHUB_REPOSITORY` without settled verdicts |
| `python3 -m triage pr [--number N]` | Triage open PRs (or PR `#N`) and auto-assign reviewers/assignees when write mode is enabled |
| `python3 -m triage feedback --number N` | Process maintainer `/triage accept` or `/triage reject` comments |
| `python3 -m triage eval` | Run duplicate retrieval (when pairs exist) + PR owner routing backtest |

### Inspect the Graph Directly

With the `relate` CLI installed, run the queries in [docs/queries.cypher](file:///Users/bhaveshbhatt/Downloads/triage/docs/queries.cypher) against `work/triage.rl`:

```bash
relate --database work/triage.rl --read-only "MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n ORDER BY n DESC"
relate --database work/triage.rl --read-only "MATCH (v:Verdict)-[:ABOUT]->(n) RETURN v.kind, v.status, n.id ORDER BY v.created DESC LIMIT 10"

# Or expose the graph over HTTP + MCP for AI agents
relate serve --database work/triage.rl
```

### Run Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## GitHub Actions Deployment & Safety

1. **Bootstrap the `triage-store` branch** once in your repo (or fork):
   ```bash
   git checkout --orphan triage-store && git rm -rf . && cp relate/relate_issues.rl triage.rl
   git add triage.rl && git commit -m "chore: init triage store" && git push -u origin triage-store
   git checkout main
   ```
   *(Or run `python3 -m triage ingest owner/repo --store triage.rl` first to seed your own repo history.)*

2. **Optional repository settings:** Add `GEMINI_API_KEY` as a repo secret (for LLM graph reasoning) and set repo variable `TRIAGE_POST=1` when you are ready to post comments, labels, and reviewer/assignee assignments.

Three workflows are included under `.github/workflows/`:
- **[triage.yml](file:///Users/bhaveshbhatt/Downloads/triage/.github/workflows/triage.yml):** Triggers on `issues`, `pull_request_target`, and maintainer `/triage accept|reject` `issue_comment` events. Checks out the `.rl` database from the `triage-store` branch, runs triage, uploads run transcripts (`runs/`), and updates `triage-store`.
- **[refresh.yml](file:///Users/bhaveshbhatt/Downloads/triage/.github/workflows/refresh.yml):** Daily cron job (`17 3 * * *`) refreshing the graph from GitHub.
- **[ci.yml](file:///Users/bhaveshbhatt/Downloads/triage/.github/workflows/ci.yml):** Runs `relate` smoke checks, [scripts/spike.py](file:///Users/bhaveshbhatt/Downloads/triage/scripts/spike.py), `demo`, `demo-pr`, and `eval`.

### Built-in Guardrails
- **Dry-run by default:** GitHub comments, reviewer requests, and assignee updates are disabled unless `TRIAGE_POST=1` is explicitly set.
- **Same-repo lock + denylist:** Writes only target `GITHUB_REPOSITORY` and explicitly deny `relatedb/relate` in [triage/gh.py](file:///Users/bhaveshbhatt/Downloads/triage/triage/gh.py).
- **No accidental pings:** Usernames render as `` `login` `` unless `TRIAGE_MENTION=1`.
- **Read-only LLM sandbox:** The model can only execute read-only Cypher via `relate --read-only --mode envelope` and treats all GitHub issue/PR text as untrusted data.

### Configuration Environment Variables

| Variable | Default | Description |
|---|---|---|
| `TRIAGE_STORE` | `work/triage.rl` | Path to the `.rl` Relate database file |
| `TRIAGE_POST` | `0` | Set to `1` to enable posting comments and assigning PRs/issues |
| `TRIAGE_MENTION` | `0` | Set to `1` to render `@login` pings instead of inline code |
| `TRIAGE_MODEL` | `gemini-3.0-flash` | Gemini model used when `GEMINI_API_KEY` is set |
| `TRIAGE_DUP_THRESHOLD` | `0.80` | Heuristic cosine threshold for duplicate classification |
| `TRIAGE_REL_THRESHOLD` | `0.65` | Heuristic cosine threshold for related classification |

---

## Known Limits
- **PR file cap during ingest:** GitHub GraphQL queries fetch up to 50 files per PR and 20 reviews per PR.
- **Single-writer `.rl` model:** Designed for single-writer CI jobs (enforced via `concurrency: { group: triage-store }` in GitHub Actions).
- **Heuristic fallback:** When `GEMINI_API_KEY` is unset, verdicts use deterministic vector/full-text/graph rules and still write full graph evidence.

---

## Built With
- [Relate](https://relatedb.ai) (`relate-db` 1.5.0 / `Relate v1.5.0`) — embedded Rust graph + full-text + vector database
- `fastembed` (`0.9.1`, `BAAI/bge-small-en-v1.5`) — local 384-d text embeddings
- `google-genai` (`2.34.0`, `gemini-3.0-flash`) — optional graph-reasoning agent
- `requests` (`2.34.2`) & GitHub GraphQL / REST API
