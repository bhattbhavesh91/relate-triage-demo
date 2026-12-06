// What is in the graph?
MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n ORDER BY n DESC;

// Every verdict, what it points at, and whether a maintainer agreed
MATCH (v:Verdict)-[:ABOUT]->(i:Issue)
OPTIONAL MATCH (v)-[p:POINTS_TO]->(c:Issue)
RETURN i.id, v.kind, v.status, v.confidence, c.id, p.rank ORDER BY v.created DESC, p.rank LIMIT 25;

// The full evidence path for one issue
MATCH path = (i:Issue {id: $id})-[:DUPLICATE_OF]->{0,5}(:Issue)<-[:FIXES]-(:PullRequest)-[:TOUCHES]->(:File)
RETURN path LIMIT 10;

// Who knows this file?
MATCH (:File {path: $path})<-[:TOUCHES]-(pr)<-[:AUTHORED|REVIEWED]-(u:User)
RETURN u.login, count(DISTINCT pr) AS prs ORDER BY prs DESC LIMIT 5;