import { Hono } from "hono";
import { env } from "cloudflare:workers";
import {
  EXACT_NODE_SQL,
  PUBLIC_EDGES_SQL,
  SEARCH_SQL,
  routeExactQuery,
  sanitizeFtsQuery,
} from "../lib/search";

export interface AppBindings {
  DB: D1Database;
  CONTENT_BUCKET: R2Bucket;
  ENVIRONMENT: string;
  PUBLIC_SITE_URL: string;
  MAX_GRAPH_NODES: string;
  PUBLIC_ENRICHMENT_ENABLED: string;
}

const MAX_GRAPH_NODES = 60;

const NODE_ID_RE = /^(?:IN_[A-Z]{2,3}_[0-9]{4}_[0-9A-Z]+(?::[A-Z0-9_]+)*|CASE_[A-Z0-9_]{8,64})$/;
const INSTRUMENT_ID_RE = /^IN_[A-Z]{2,3}_[0-9]{4}_[0-9A-Z]+$/;

/** Recursively drop any fixture/commentary marked other than VERIFIED. */
function filterUnverified(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value
      .map((item) => filterUnverified(item))
      .filter((item) => item !== undefined);
  }
  if (value && typeof value === "object") {
    const obj = value as Record<string, unknown>;
    if (typeof obj.review_state === "string" && obj.review_state !== "VERIFIED") {
      return undefined;
    }
    const out: Record<string, unknown> = {};
    for (const [key, child] of Object.entries(obj)) {
      const filtered = filterUnverified(child);
      if (filtered === undefined) continue;
      if (Array.isArray(filtered) && filtered.length === 0 && key === "editorialFixtures") continue;
      out[key] = filtered;
    }
    return out;
  }
  return value;
}

async function readR2Json(key: string): Promise<Record<string, unknown> | null> {
  const bindings = env as unknown as AppBindings;
  if (!bindings.CONTENT_BUCKET) return null;
  const object = await bindings.CONTENT_BUCKET.get(key);
  if (!object) return null;
  const text = await object.text();
  return JSON.parse(text) as Record<string, unknown>;
}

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
};

const app = new Hono();

app.get("/api/health", (c) => {
  return c.json({
    ok: true,
    service: "lexgraph-india",
    milestone: "Phase 1 — 8-node pilot",
    public_enrichment_enabled: false,
  });
});

app.get("/api/search", async (c) => {
  const raw = c.req.query("q") ?? "";
  const limitParam = c.req.query("limit");
  let limit = 20;
  if (limitParam !== undefined) {
    if (!/^\d+$/.test(limitParam) || Number(limitParam) < 1) {
      return c.json({ error: "limit must be a positive integer" }, 400);
    }
    limit = Math.min(Number(limitParam), 50);
  }

  if (!raw.trim()) {
    return c.json({ query: raw, mode: "empty", results: [], message: "Provide ?q=" });
  }

  const db = (env as unknown as AppBindings).DB;

  // 1. Deterministic exact-identifier router runs BEFORE FTS5.
  const exact = routeExactQuery(raw);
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
    const row = await db.prepare(EXACT_NODE_SQL).bind(exact.nodeId).first<SearchRow>();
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

  // 3. Release-isolated FTS5 search.
  const active = await db
    .prepare("SELECT release_id FROM active_release WHERE id = 1")
    .first<{ release_id: string }>();
  if (!active) {
    return c.json({ query: raw, mode: "empty", results: [], message: "No active release." });
  }

  const { results } = await db
    .prepare(SEARCH_SQL)
    .bind(active.release_id, ftsQuery, limit)
    .all<SearchRow>();

  return c.json({ query: raw, mode: "fts", release_id: active.release_id, results });
});

app.get("/api/graph/ego/:nodeId", async (c) => {
  const nodeId = c.req.param("nodeId");
  const limitRaw = c.req.query("limit") ?? String(MAX_GRAPH_NODES);
  const offsetRaw = c.req.query("offset") ?? "0";
  const limit = Number(limitRaw);
  const offset = Number(offsetRaw);

  if (!Number.isInteger(limit) || limit < 1) {
    return c.json({ error: "limit must be a positive integer" }, 400);
  }
  if (!Number.isInteger(offset) || offset < 0) {
    return c.json({ error: "offset must be a non-negative integer" }, 400);
  }
  if (!/^[A-Z0-9:_]+$/.test(nodeId)) {
    return c.json({ error: "Invalid node identifier" }, 400);
  }
  const cappedLimit = Math.min(limit, MAX_GRAPH_NODES);

  const db = (env as unknown as AppBindings).DB;
  const active = await db
    .prepare("SELECT release_id FROM active_release WHERE id = 1")
    .first<{ release_id: string }>();
  if (!active) {
    return c.json({ center: nodeId, nodes: [], edges: [], capped_at: MAX_GRAPH_NODES });
  }

  const center = await db
    .prepare(
      `SELECT rn.node_id, rn.slug, rn.node_type, rn.code_label, rn.title, rn.citation,
              rn.status, rn.authority_score
       FROM active_release AS ar
       JOIN release_nodes AS rn ON rn.release_id = ar.release_id
       WHERE ar.id = 1 AND rn.node_id = ?1
       LIMIT 1`
    )
    .bind(nodeId)
    .first<SearchRow>();

  if (!center) {
    return c.json({ error: "Node not found in active release" }, 404);
  }

  const { results: edges } = await db
    .prepare(PUBLIC_EDGES_SQL)
    .bind(nodeId)
    .all<{ source_id: string; target_id: string; rel_type: string; label: string; review_state: string }>();

  // Hard cap at 60 nodes, center counted once.
  const neighborIds: string[] = [];
  for (const edge of edges) {
    const neighbor = edge.source_id === nodeId ? edge.target_id : edge.source_id;
    if (neighbor !== nodeId && !neighborIds.includes(neighbor)) {
      neighborIds.push(neighbor);
    }
  }
  const slice = neighborIds.slice(offset, offset + Math.max(cappedLimit - 1, 0));
  const nodes: SearchRow[] = [center];

  if (slice.length > 0) {
    const placeholders = slice.map(() => "?").join(", ");
    const stmt = db.prepare(
      `SELECT rn.node_id, rn.slug, rn.node_type, rn.code_label, rn.title, rn.citation,
              rn.status, rn.authority_score
       FROM active_release AS ar
       JOIN release_nodes AS rn ON rn.release_id = ar.release_id
       WHERE ar.id = 1 AND rn.node_id IN (${placeholders})`
    );
    const { results: neighbors } = await stmt.bind(...slice).all<SearchRow>();
    nodes.push(...neighbors);
  }

  const included = new Set(nodes.map((n) => n.node_id));
  const visibleEdges = edges.filter(
    (e) => included.has(e.source_id) && included.has(e.target_id)
  );

  return c.json({
    center: nodeId,
    nodes,
    edges: visibleEdges,
    capped_at: MAX_GRAPH_NODES,
    truncated: neighborIds.length > slice.length,
  });
});

app.get("/api/node/:nodeId", async (c) => {
  const nodeId = c.req.param("nodeId");
  if (!NODE_ID_RE.test(nodeId)) {
    return c.json({ error: "Invalid node identifier" }, 400);
  }

  const db = (env as unknown as AppBindings).DB;
  const row = await db
    .prepare(
      `SELECT ar.release_id AS release_id, rn.node_id, rn.node_type, rn.revision_id, rn.r2_key, rn.slug, rn.title,
              rn.editorial_review_state, lr.source_hash,
              lr.editorial_review_state AS revision_review_state
       FROM active_release AS ar
       JOIN release_nodes AS rn ON rn.release_id = ar.release_id
       JOIN legal_revisions AS lr ON lr.revision_id = rn.revision_id AND lr.node_id = rn.node_id
       WHERE ar.id = 1 AND rn.node_id = ?1
       LIMIT 1`
    )
    .bind(nodeId)
    .first<{
      release_id: string;
      node_id: string;
      node_type: string;
      revision_id: string;
      r2_key: string;
      slug: string;
      title: string;
      editorial_review_state: string;
      source_hash: string;
      revision_review_state: string;
    }>();

  if (!row) {
    return c.json({ error: "Node not found in active release" }, 404);
  }

  let content: Record<string, unknown>;
  try {
    const fetched = await readR2Json(row.r2_key);
    if (!fetched) return c.json({ error: "Node content is not available" }, 502);
    content = fetched;
  } catch {
    return c.json({ error: "Node content is not valid JSON" }, 502);
  }

  const editorialVerified =
    row.editorial_review_state === "VERIFIED" && row.revision_review_state === "VERIFIED";
  if (!editorialVerified) {
    delete content.editorial;
    delete content.dropboxes;
    delete content.metadataGrid;
  }
  const publicContent = filterUnverified(content) as Record<string, unknown>;

  return c.json({
    release_id: row.release_id,
    data: publicContent,
    meta: {
      node_id: row.node_id,
      revision_id: row.revision_id,
      r2_key: row.r2_key,
      source_hash: row.source_hash,
      editorial_review_state: row.editorial_review_state,
    },
  });
});

app.get("/api/acts/:instrumentId/manifest", async (c) => {
  const instrumentId = c.req.param("instrumentId");
  if (!INSTRUMENT_ID_RE.test(instrumentId)) {
    return c.json({ error: "Invalid instrument identifier" }, 400);
  }

  const db = (env as unknown as AppBindings).DB;
  const row = await db
    .prepare(
      `SELECT rm.release_id, rm.instrument_id, rm.r2_key, rm.manifest_hash
       FROM active_release AS ar
       JOIN release_manifests AS rm ON rm.release_id = ar.release_id
       WHERE ar.id = 1 AND rm.instrument_id = ?1
       LIMIT 1`
    )
    .bind(instrumentId)
    .first<{
      release_id: string;
      instrument_id: string;
      r2_key: string;
      manifest_hash: string;
    }>();

  if (!row) {
    return c.json({ error: "Manifest not found in active release" }, 404);
  }

  let manifest: Record<string, unknown>;
  try {
    const fetched = await readR2Json(row.r2_key);
    if (!fetched) return c.json({ error: "Manifest content is not available" }, 502);
    manifest = fetched;
  } catch {
    return c.json({ error: "Manifest content is not valid JSON" }, 502);
  }

  return c.json({
    release_id: row.release_id,
    instrument_id: row.instrument_id,
    meta: { r2_key: row.r2_key, manifest_hash: row.manifest_hash },
    manifest,
  });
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
