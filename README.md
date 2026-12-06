# Triage: a duplicate-and-owner agent for open-source maintainers

New issue in -> one comment out: the likely duplicate, the PR that fixed it, the files it touched,
and who to ask. Every claim in the comment is a path in a graph you can open.

## How we use Relate, and why
- What connects to what: Issue -DUPLICATE_OF-> Issue <-FIXES- PullRequest -TOUCHES-> File; User -AUTHORED|REVIEWED-> PullRequest;
  Verdict -ABOUT-> Issue, -POINTS_TO-> Issue, -SUGGESTS-> User.
- Why a graph: "this looks like #287" is search. "#287 was a duplicate of #250, fixed by PR #301 in
  src/parser.rs, reviewed by alice" is a traversal.
- Storage mode: a single `.rl` file. Each Action run is one process and one writer, the file is committed
  to the `triage-store` branch, and there is nothing to host. We did not use a directory store because we
  don't need live follow, and memory mode would lose verdicts between runs.
- Relate capabilities used: embedded Python library, CLI in read-only envelope mode (the agent's tool),
  full-text index, vector index, SEARCH, quantified path patterns, constraints, MCP server (optional).

## Try it in two minutes (no API keys)
    pip install -r requirements.txt
    python -m triage demo
    python -m triage demo-pr
Inspect the graph: install the CLI, then run the queries in docs/queries.cypher against work/triage.rl.

## Does it work?
<paste the table printed by `python -m triage eval`; state repo, caps, date, and n>
Reproduce: `python -m triage ingest <repo> --store work/eval.rl && python -m triage eval --store work/eval.rl`

## Install on your repo          <bootstrap branch, variables, the two workflows>
## Safety                        <dry run by default; posts only to its own repo; no upstream links or pings; model is read-only>
## Limits                        <backfill caps, one writer, unmarked duplicates, 50 files per PR>
## Built with / disclosure
Relate <version>, fastembed (BAAI/bge-small-en-v1.5), google-genai (<model>), requests, GitHub GraphQL API.
Built with AI assistance: <list every tool, including this conversation>. <State what you wrote or reviewed yourself.>