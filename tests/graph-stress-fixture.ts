import { execFileSync } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { convertV4MiniflareOptions, Miniflare } from "miniflare";

export const ROOT = "IN_CEN_1872_09";
export const CENTER = `${ROOT}:S2`;
export const SMALL_CENTER = `${ROOT}:S25`;
export const RELEASE = "REL_GRAPH_STRESS_TEST_ONLY";
export const CASE = "CASE_GRAPH_STRESS_REVIEWED";
export const DRAFT = "CASE_GRAPH_STRESS_DRAFT_CANARY";
export const HIDDEN_EDGE_LABEL = "GRAPH_STRESS_HIDDEN_TREATMENT_CANARY";
const DATE = "2026-01-01T00:00:00Z";
const EV = "EV_GRAPH_STRESS_TEST_ONLY";

const actSlug = "indian-contract-act-1872";
const root = { id: ROOT, slug: actSlug, type: "INSTRUMENT", parent: null, score: 200 };
const centers = [2, 25].map((n) => ({ id: `${ROOT}:S${n}`, slug: `section-${n}`, type: "PROVISION", parent: ROOT, score: 150 }));
export const provisions = Array.from({ length: 100 }, (_, i) => ({
  id: `${ROOT}:S${100 + i}`, slug: `section-${100 + i}`, type: "PROVISION", parent: ROOT,
  score: 100 - Math.floor(i / 5), // Scores tie in groups of five.
}));
export const children = centers.flatMap(({ id, slug }) => Array.from({ length: 10 }, (_, i) => ({
  id: `${id}:CL_${i}`, slug: `${slug}-clause-${i}`, type: "SUB_CLAUSE", parent: id, score: 1,
})));
const cases = [CASE, DRAFT].map((id, i) => ({ id, slug: `graph-stress-case-${i}`, type: "CASE", parent: null, score: 120 }));
export const fixtureNodes = [root, ...centers, ...provisions, ...children, ...cases];

const schemaFiles = ["migrations/0001_initial_schema.sql", "build/pilot/sql/REL_PILOT_1.sql", "build/pilot/sql/activate_rel_pilot_1.sql",
  "build/seed/sql/REL_SEED_STATUTES_1.sql", "build/seed/sql/activate_rel_seed_statutes_1.sql"];

export async function makeWorker(): Promise<Miniflare> {
  const dist = process.env.LEXGRAPH_GRAPH_STRESS_DIST;
  if (!dist) throw new Error("Set LEXGRAPH_GRAPH_STRESS_DIST to an isolated Astro --outDir build");
  const config = JSON.parse(readFileSync(resolve(dist, "server/wrangler.json"), "utf8"));
  // Miniflare owns this in-memory D1/R2 state and binds a fresh loopback port;
  // no config discovery, persisted Wrangler state, or remote bindings.
  const mf = new Miniflare(convertV4MiniflareOptions({
    host: "127.0.0.1", port: 0, name: "lexgraph-graph-stress",
    modules: true, modulesRoot: resolve(dist, "server"), scriptPath: resolve(dist, "server", config.main),
    modulesRules: [{ type: "ESModule", include: ["**/*.mjs", "**/*.js"] }],
    compatibilityDate: config.compatibility_date, compatibilityFlags: config.compatibility_flags,
    bindings: config.vars,
    assets: { directory: resolve(dist, "client"), binding: "ASSETS", routerConfig: { has_user_worker: true } },
    d1Databases: { DB: randomUUID() }, r2Buckets: { CONTENT_BUCKET: "fixture-only" }, kvNamespaces: ["SESSION"],
  }));
  try {
    const db = await mf.getD1Database("DB");
    // SQLite's parser finds complete statements, including multiline triggers.
    const statements = JSON.parse(execFileSync("python3", ["-c", `
import json, pathlib, sqlite3, sys
statements = []
for path in sys.argv[1:]:
    pending = ""
    for line in pathlib.Path(path).read_text().splitlines(keepends=True):
        if line.lstrip().startswith("--"):
            continue
        pending += line
        if sqlite3.complete_statement(pending):
            statements.append(pending.strip())
            pending = ""
    if pending.strip():
        raise ValueError(f"Incomplete SQL in {path}")
print(json.dumps(statements))
`, ...schemaFiles], { encoding: "utf8", maxBuffer: 8 * 1024 * 1024 })) as string[];
    for (let i = 0; i < statements.length; i += 50) {
      await db.batch(statements.slice(i, i + 50).map((sql) => db.prepare(sql)));
    }
    return mf;
  } catch (error) {
    await mf.dispose();
    throw error;
  }
}

export async function activateStress(mf: Miniflare) {
  const db = await mf.getD1Database("DB");
  const r2 = await mf.getR2Bucket("CONTENT_BUCKET");
  const run = (sql: string, ...args: unknown[]) => db.prepare(sql).bind(...args).run();
  await run("INSERT INTO releases (release_id, coverage_notice) VALUES (?1, 'Isolated graph test fixture, not legal text')", RELEASE);
  await run(`INSERT INTO source_evidence (evidence_id, source_url, final_url, source_authority, provenance,
    page_or_para, retrieved_at, licence, document_hash, review_state, reviewer, reviewed_at)
    VALUES (?1, 'https://example.invalid/fixture', 'https://example.invalid/fixture', 'COURT_PORTAL', 'OFFICIAL_TEXT',
    'synthetic para 1', ?2, 'test only', 'synthetic', 'VERIFIED', 'synthetic fixture', ?2)`, EV, DATE);

  const inserts = [];
  for (const { id, slug, type, parent, score } of fixtureNodes) {
    const rev = `REV_GRAPH_STRESS_${id.replaceAll(":", "_")}`;
    const status = type === "CASE" ? "GOOD_LAW" : "IN_FORCE";
    const review = id === CASE ? "VERIFIED" : "UNREVIEWED";
    const instrument = type === "CASE" ? null : ROOT;
    const title = `Synthetic graph fixture ${id}`;
    const bytes = JSON.stringify({ nodeId: id, title, bareAct: "Synthetic graph fixture only — not law." });
    const digest = createHash("sha256").update(bytes).digest("hex");
    const key = `graph-stress-test-only/${digest}.json`;
    if (id !== DRAFT) await r2.put(key, bytes);
    inserts.push(
      db.prepare("INSERT OR IGNORE INTO legal_nodes (id, node_type, instrument_id, parent_id) VALUES (?,?,?,?)").bind(id, type, instrument, parent),
      db.prepare(`INSERT INTO legal_revisions (revision_id, node_id, effective_from, published_at, status,
        source_evidence_id, source_hash, extraction_version, r2_key, editorial_review_state, editorial_reviewer, editorial_reviewed_at)
        VALUES (?,?,'2100-01-01', ?, ?, ?, ?, 'graph-stress', ?, ?, ?, ?)`)
        .bind(rev, id, DATE, status, EV, digest, key, review, id === CASE ? "synthetic fixture" : null, id === CASE ? DATE : null),
      db.prepare(`INSERT INTO release_nodes (release_id,node_id,revision_id,slug,node_type,instrument_id,parent_id,
        code_label,title,status,editorial_review_state,authority_score,r2_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)`)
        .bind(RELEASE, id, rev, slug, type, instrument, parent, slug, title, status, review, score, key)
    );
  }
  for (let i = 0; i < inserts.length; i += 50) await db.batch(inserts.slice(i, i + 50));

  const edge = (source: string, target: string, rel: string, review = "VERIFIED", label: string | null = null) =>
    db.prepare(`INSERT INTO release_edges (release_id, source_id, target_id, rel_type, review_state, evidence_id, label)
      VALUES (?,?,?,?,?,?,?)`).bind(RELEASE, source, target, rel, review, EV, label);
  const edges = [
    edge(CENTER, ROOT, "PART_OF"), edge(SMALL_CENTER, ROOT, "PART_OF"),
    edge(CASE, CENTER, "INTERPRETS"), edge(CASE, CENTER, "FOLLOWS", "IN_REVIEW", HIDDEN_EDGE_LABEL),
    edge(CENTER, DRAFT, "PART_OF", "VERIFIED", DRAFT),
    edge(CENTER, CENTER, "CROSS_REF"),
    ...children.map(({ id, parent }) => edge(id, parent, "SUB_CLAUSE")),
    // Reverse insertion order so equal scores must use the canonical ID, not SQL insertion order.
    ...[...provisions].reverse().map(({ id }, index) => {
      const rel = index < 80 ? "CROSS_REF" : "PART_OF";
      return index % 2 ? edge(id, CENTER, rel) : edge(CENTER, id, rel);
    }),
    ...provisions.slice(0, 10).flatMap(({ id }) => [edge(id, CENTER, "CITES"), edge(CENTER, id, "CITES")]),
  ];
  for (let i = 0; i < edges.length; i += 50) await db.batch(edges.slice(i, i + 50));
  await db.batch([
    db.prepare("UPDATE releases SET status = 'VERIFIED' WHERE release_id = ?1").bind(RELEASE),
    db.prepare("UPDATE releases SET status = 'PUBLISHED' WHERE release_id = ?1").bind(RELEASE),
    db.prepare("UPDATE active_release SET release_id = ?1 WHERE id = 1").bind(RELEASE),
  ]);
}
