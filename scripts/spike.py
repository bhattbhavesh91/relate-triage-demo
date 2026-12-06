import os, tempfile, relate

path = os.path.join(tempfile.mkdtemp(), "spike.rl")
c = relate.connect(path)
ok = True

def t(name, q, params=None):
    global ok
    try:
        print("PASS", name, [r.data() for r in c.execute(q, params or {})][:3])
    except relate.RelateError as e:
        ok = False
        print("FAIL", name, "|", getattr(e, "neo4j_code", ""), e)

t("constraint", "CREATE CONSTRAINT i_id IF NOT EXISTS FOR (i:Issue) REQUIRE i.id IS UNIQUE")
t("fulltext index", "CREATE FULLTEXT INDEX ft IF NOT EXISTS FOR (i:Issue) ON EACH [i.title, i.body]")
t("vector index", "CREATE VECTOR INDEX vx IF NOT EXISTS FOR (i:Issue) ON (i.embedding) "
  "OPTIONS {indexConfig: {`vector.dimensions`: 3, `vector.similarity_function`: 'cosine'}}")
t("unwind merge", "UNWIND $rows AS r MERGE (i:Issue {id: r.id}) "
  "SET i.title = r.title, i.body = r.body, i.embedding = r.embedding",
  {"rows": [
      {"id": "a#1", "title": "parser crash on empty input", "body": "panic", "embedding": [1.0, 0.0, 0.0]},
      {"id": "a#2", "title": "crash parsing empty file", "body": "panic", "embedding": [0.9, 0.1, 0.0]},
      {"id": "a#3", "title": "docs typo", "body": "readme", "embedding": [0.0, 0.0, 1.0]}]})
t("foreach", "MERGE (p:PullRequest {id: 'a#9'}) WITH p "
  "FOREACH (x IN ['src/parser.rs'] | MERGE (f:File {path: x}) MERGE (p)-[:TOUCHES]->(f))")
t("edges", "MATCH (a:Issue {id:'a#2'}), (b:Issue {id:'a#1'}), (p:PullRequest {id:'a#9'}) "
  "MERGE (a)-[:DUPLICATE_OF]->(b) MERGE (p)-[:FIXES]->(b)")
t("fulltext search", "MATCH (i:Issue) SEARCH i IN (FULLTEXT INDEX ft FOR $q LIMIT 5) SCORE AS score "
  "RETURN i.id AS id, score", {"q": "crash empty"})
t("vector search", "MATCH (i:Issue) SEARCH i IN (VECTOR INDEX vx FOR $v LIMIT 5) SCORE AS score "
  "RETURN i.id AS id, score", {"v": [1.0, 0.0, 0.0]})
t("vector search + traversal", "MATCH (i:Issue) SEARCH i IN (VECTOR INDEX vx FOR $v LIMIT 5) SCORE AS score "
  "OPTIONAL MATCH (i)<-[:FIXES]-(p:PullRequest) RETURN i.id AS id, score, p.id AS pr", {"v": [1.0, 0.0, 0.0]})
t("quantified path {0,5}", "MATCH (c:Issue {id:'a#2'})-[:DUPLICATE_OF]->{0,5}(root:Issue)<-[:FIXES]-(p) "
  "RETURN root.id AS root, p.id AS pr")
t("EXISTS subquery", "MATCH (i:Issue) WHERE NOT EXISTS { (i)-[:DUPLICATE_OF]->() } RETURN count(i) AS n")
t("hybrid in one statement (optional)", """
  CALL { MATCH (i:Issue) SEARCH i IN (VECTOR INDEX vx FOR $v LIMIT 5) SCORE AS s RETURN i, s, 'vector' AS src
         UNION ALL
         MATCH (i:Issue) SEARCH i IN (FULLTEXT INDEX ft FOR $q LIMIT 5) SCORE AS s RETURN i, s, 'fulltext' AS src }
  RETURN i.id AS id, collect(src) AS via ORDER BY size(via) DESC""", {"v": [1.0, 0.0, 0.0], "q": "crash empty"})
c.close()

ro = relate.connect(path, read_only=True)
print("PASS reopen read-only", ro.execute("MATCH (n) RETURN count(n) AS n").single().n)
ro.close()
print("\nALL REQUIRED CHECKS PASSED" if ok else "\nFIX THE FAILURES ABOVE BEFORE GOING ON")