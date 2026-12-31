import { Hono } from "hono";
import { isCanonicalId } from "../lib/ids";
import {
  EXACT_NODE_SQL,
  SEARCH_SQL,
  routeExactQuery,
  sanitizeFtsQuery,
} from "../lib/search";
import { setActiveReleaseTelemetry } from "../lib/server/telemetry";
import {
  MAX_GRAPH_NODES,
  getActiveRelease,
  deriveCanonicalPath,
  getDb,
  getGraphEgo,
  getManifestForInstrument,
  getNodeContent,
} from "../lib/server/content";

type SearchRow = {
  node_id: string;
  slug: string;
  node_type: string;
  code_label: string;
  title: string;
  citation: string | null;
  status: string;
  authority_score: number;
  rank_score?: number;
  canonical_path?: string | null;
  release_id?: string;
};

const app = new Hono();
const GRAPH_FLAGS = ["includeCases", "includeCross", "expandSubclauses"] as const;

app.get("/api/health", async (c) => {
  c.header("Cache-Control", "no-store");
  try {
    const probe = await getDb().prepare("SELECT 1 AS ok LIMIT 1").first<{ok: number}>();
    if (probe?.ok !== 1) throw new Error("D1 readiness failed");
  } catch {
    return c.json({ ok: false, error: "DATABASE_UNAVAILABLE", public_enrichment_enabled: false }, 503);
  }
  return c.json({
    ok: true,
    service: "lexgraph-india",
    milestone: "Phase 5A — Indian Contract Act, 1872 statutory seed",
    public_enrichment_enabled: false,
  });
});

app.get("/api/search", async (c) => {
  const raw = c.req.query("q") ?? "";
  if (raw.length > 120 || (c.req.queries("q")?.length ?? 0) > 1 || (c.req.queries("limit")?.length ?? 0) > 1) {
    return c.json({ error: "Use a single query of up to 120 characters and a single limit" }, 400);
  }
  const limitParam = c.req.query("limit");
  let limit = 20;
  if (limitParam !== undefined) {
    if (!/^\d+$/.test(limitParam) || !Number.isSafeInteger(Number(limitParam)) || Number(limitParam) < 1) {
      return c.json({ error: "limit must be a positive integer" }, 400);
    }
    limit = Math.min(Number(limitParam), 30);
  }

  if (!raw.trim()) {
    return c.json({ query: raw, mode: "empty", results: [], message: "Provide ?q=" });
  }

  const db = getDb();

  // 1. Deterministic exact-identifier router runs BEFORE FTS5.
  const exact = routeExactQuery(raw);
  if (exact.kind === "invalid") return c.json({ error: "Invalid identifier" }, 400);
  if (exact.kind === "scope_required") {
    return c.json({
      query: raw,
      mode: "scope_required",
      message: `Specify an Act for Section ${exact.section}.`,
      candidates: exact.candidates,
      results: [],
    });
  }
  if (exact.kind === "node") {
    // Exactly one indexed active_release -> release_nodes lookup (LIMIT 1); no FTS5 call.
    const row = await db.prepare(EXACT_NODE_SQL).bind(exact.nodeId).first<SearchRow>();
    if (row) {
      if (row.release_id) setActiveReleaseTelemetry(row.release_id);
      row.canonical_path = deriveCanonicalPath(row);
    }
    return c.json({
      query: raw,
      mode: "exact",
      matched_by: exact.matchedBy,
      results: row ? [row] : [],
    });
  }

  // 2. Sanitize free text; zero surviving tokens skips MATCH entirely.
  const ftsQuery = sanitizeFtsQuery(raw);
  if (!ftsQuery) {
    return c.json({
      query: raw,
      mode: "empty",
      results: [],
      message: "No searchable terms survived query sanitization.",
    });
  }

  // 3. Release-isolated FTS5 search: one SQL round-trip (active release JOINed in SQL).
  const { results } = await db
    .prepare(SEARCH_SQL)
    .bind(ftsQuery, limit)
    .all<SearchRow>();
  let releaseId = results[0]?.release_id ?? null;
  if (releaseId) setActiveReleaseTelemetry(releaseId);
  if (!releaseId) {
    // Preserve release_id on zero-result FTS queries; active release lookup only
    // happens on this empty-result edge, never on the normal ranked path.
    const active = await getActiveRelease(db);
    if (!active) {
      return c.json({ query: raw, mode: "empty", results: [], message: "No active release." });
    }
    releaseId = active.release_id;
  }
  for (const row of results) {
    row.canonical_path = deriveCanonicalPath(row);
  }

  c.header("Cache-Control", "no-cache, must-revalidate");
  c.header("X-Lexgraph-Release", releaseId);
  return c.json({ query: raw, mode: "fts", release_id: releaseId, results });
});

app.get("/api/graph/ego/:nodeId", async (c) => {
  const nodeId = c.req.param("nodeId");
  const limitRaw = c.req.query("limit") ?? String(MAX_GRAPH_NODES);
  const offsetRaw = c.req.query("offset") ?? "0";
  const limit = Number(limitRaw);
  const offset = Number(offsetRaw);

  if ((c.req.queries("limit")?.length ?? 0) > 1 || (c.req.queries("offset")?.length ?? 0) > 1) {
    return c.json({ error: "Duplicate graph parameter" }, 400);
  }
  if (!/^\d+$/.test(limitRaw) || !Number.isSafeInteger(limit) || limit < 1) {
    return c.json({ error: "limit must be a positive integer" }, 400);
  }
  if (!/^\d+$/.test(offsetRaw) || !Number.isSafeInteger(offset) || offset < 0) {
    return c.json({ error: "offset must be a non-negative safe integer" }, 400);
  }
  if (!isCanonicalId(nodeId)) {
    return c.json({ error: "Invalid node identifier" }, 400);
  }
  const flags: Partial<Record<(typeof GRAPH_FLAGS)[number], boolean>> = {};
  for (const flag of GRAPH_FLAGS) {
    const values = c.req.queries(flag);
    if (!values) continue;
    if (values.length !== 1 || (values[0] !== "0" && values[0] !== "1")) {
      return c.json({ error: `${flag} must be a single 0 or 1` }, 400);
    }
    flags[flag] = values[0] === "1";
  }

  const result = await getGraphEgo(nodeId, limit, offset, flags);
  if (!result) {
    return c.json({ error: "Node not found in active release" }, 404);
  }
  c.header("Cache-Control", "no-cache, must-revalidate");
  return c.json(result);
});

app.get("/api/node/:nodeId", async (c) => {
  const nodeId = c.req.param("nodeId");
  if (!isCanonicalId(nodeId)) {
    return c.json({ error: "Invalid node identifier" }, 400);
  }

  try {
    const result = await getNodeContent(nodeId);
    if (!result) {
      return c.json({ error: "Node not found in active release" }, 404);
    }
    c.header("Cache-Control", "no-cache, must-revalidate");
    c.header("X-Lexgraph-Release", result.release_id);
    c.header("X-Lexgraph-R2-Key", result.meta.r2_key);
    return c.json({
      release_id: result.release_id,
      data: result.data,
      meta: result.meta,
    });
  } catch (error) {
    const message = error instanceof Error ? error.message : "Unknown error";
    return c.json(
      { error: message.includes("not valid JSON") ? "Node content is not valid JSON" : "Node content is not available" },
      502
    );
  }
});

app.get("/api/acts/:instrumentId/manifest", async (c) => {
  const instrumentId = c.req.param("instrumentId");
  if (!/^IN_[A-Z]{2,3}_[0-9]{4}_[0-9A-Z]+$/.test(instrumentId)) {
    return c.json({ error: "Invalid instrument identifier" }, 400);
  }

  try {
    const result = await getManifestForInstrument(instrumentId);
    if (!result) {
      return c.json({ error: "Manifest not found in active release" }, 404);
    }
    c.header("Cache-Control", "no-cache, must-revalidate");
    c.header("X-Lexgraph-Release", result.release_id);
    c.header("X-Lexgraph-R2-Key", result.meta.r2_key);
    return c.json({
      release_id: result.release_id,
      instrument_id: result.instrument_id,
      meta: result.meta,
      counts: (result.manifest as Record<string, unknown>).counts ?? null,
      manifest: result.manifest,
    });
  } catch {
    return c.json({ error: "Manifest content is not valid JSON" }, 502);
  }
});

app.post("/api/enrich/:nodeId", (c) => {
  // Disabled publicly for the pilot / v1.
  return c.json(
    {
      error: "Public enrichment is disabled for the pilot.",
      public_enrichment_enabled: false,
    },
    503
  );
});

app.notFound((c) => c.json({ error: "Not found" }, 404));

export { app };
export default app;
