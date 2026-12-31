import { TREATMENT_RELS, VISIBLE_EDGE as TREATMENT_FILTER_SQL, visibleNode } from "./visibility";
import { env } from "cloudflare:workers";
import { instrumentDatabase, setActiveReleaseTelemetry } from "./telemetry";

export interface AppBindings {
  DB: D1Database;
  CONTENT_BUCKET: R2Bucket;
  ENVIRONMENT: string;
  PUBLIC_SITE_URL: string;
  MAX_GRAPH_NODES: string;
  PUBLIC_ENRICHMENT_ENABLED: string;
}

export const MAX_GRAPH_NODES = 60;
// Bound materialised directory/SSR metadata independently of the 60-node ego
// page. Fetch a sentinel row so an oversized snapshot never appears complete.
const SNAPSHOT_FETCH = 10_001;
function requireComplete(...groups: unknown[][]): void {
  if (groups.some(rows => rows.length >= SNAPSHOT_FETCH)) throw new Error("Snapshot requires pagination");
}
export function getBindings(): AppBindings {
  return env as unknown as AppBindings;
}

/** Instrumented D1 handle used by every server loader and API route. */
export function getDb(): D1Database {
  return instrumentDatabase(getBindings().DB);
}

// ---------------------------------------------------------------------------
// Immutable content-addressed R2 cache: bounded in-isolate Map (works on
// *.workers.dev) + caches.default as an additive layer for custom domains.
// ---------------------------------------------------------------------------
const R2_MEMORY_CACHE_MAX = 200;
const R2_MEMORY_CACHE = new Map<string, string>();

export function getR2CacheStats(): { entries: number; max: number } {
  return { entries: R2_MEMORY_CACHE.size, max: R2_MEMORY_CACHE_MAX };
}

function memoryGetR2(key: string): string | null {
  const text = R2_MEMORY_CACHE.get(key);
  if (text === undefined) return null;
  // Refresh recency in insertion order.
  R2_MEMORY_CACHE.delete(key);
  R2_MEMORY_CACHE.set(key, text);
  return text;
}

function memorySetR2(key: string, text: string): void {
  if (R2_MEMORY_CACHE.has(key)) {
    R2_MEMORY_CACHE.delete(key);
  } else if (R2_MEMORY_CACHE.size >= R2_MEMORY_CACHE_MAX) {
    const oldest = R2_MEMORY_CACHE.keys().next().value;
    if (oldest !== undefined) R2_MEMORY_CACHE.delete(oldest);
  }
  R2_MEMORY_CACHE.set(key, text);
}

function r2CacheRequest(key: string): Request {
  return new Request(`https://lexgraph.in/__immutable-r2/${encodeURIComponent(key)}`);
}

function defaultCache(): Cache | null {
  try {
    if (typeof caches === "undefined") return null;
    const storage = caches as unknown as CacheStorage & { default?: Cache };
    return storage.default ?? null;
  } catch {
    return null;
  }
}

async function edgeCacheGetR2(key: string): Promise<string | null> {
  try {
    const cache = defaultCache();
    if (!cache) return null;
    const response = await cache.match(r2CacheRequest(key));
    if (!response) return null;
    return await response.text();
  } catch {
    return null;
  }
}

async function edgeCachePutR2(key: string, text: string): Promise<void> {
  try {
    const cache = defaultCache();
    if (!cache) return;
    const response = new Response(text, {
      headers: {
        "Content-Type": "application/json",
        "Cache-Control": "public, max-age=31536000, immutable",
      },
    });
    await cache.put(r2CacheRequest(key), response);
  } catch {
    // caches.default is a no-op on *.workers.dev; the in-isolate Map still works.
  }
}

async function verifyObject(key: string, text: string): Promise<Record<string, unknown>> {
  const bytes = new TextEncoder().encode(text);
  if (bytes.byteLength >= 2_000_000) throw new Error("R2 object too large");
  const sum = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  const digest = Array.from(sum, b => b.toString(16).padStart(2, "0")).join("");
  if (!key.endsWith(`/${digest}.json`)) throw new Error("R2 content digest mismatch");
  const parsed: unknown = JSON.parse(text);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("Invalid R2 shape");
  return parsed as Record<string, unknown>;
}

export async function readR2Json(key: string): Promise<Record<string, unknown> | null> {
  const cached = memoryGetR2(key);
  if (cached !== null) return JSON.parse(cached) as Record<string, unknown>;
  const edge = await edgeCacheGetR2(key);
  if (edge !== null) {
    try {
      const data = await verifyObject(key, edge);
      memorySetR2(key, edge);
      return data;
    } catch {
      // A damaged cached copy is replaceable only with verified origin bytes.
    }
  }
  const bucket = getBindings().CONTENT_BUCKET;
  if (!bucket) return null;
  const object = await bucket.get(key);
  if (!object) return null;
  if (object.size >= 2_000_000) throw new Error("R2 object too large");
  const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await object.arrayBuffer());
  const parsed = await verifyObject(key, text);
  memorySetR2(key, text);
  await edgeCachePutR2(key, text);
  return parsed;
}

/** Recursively drop any fixture/commentary marked other than VERIFIED. */
export function filterUnverified(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value
      .map((item) => filterUnverified(item))
      .filter((item) => item !== undefined);
  }
  if (value && typeof value === "object") {
    const obj = value as Record<string, unknown>;
    if (["review_state", "reviewState"].some(k => Object.hasOwn(obj, k) && obj[k] !== "VERIFIED")) {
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

export interface ActiveRelease {
  release_id: string;
}

export async function getActiveRelease(db: D1Database): Promise<ActiveRelease | null> {
  const active = await db.prepare("SELECT release_id FROM active_release WHERE id = 1").first<ActiveRelease>();
  if (active) setActiveReleaseTelemetry(active.release_id);
  return active;
}

export interface ReleaseNodeRow {
  release_id: string;
  node_id: string;
  node_type: string;
  slug: string;
  parent_id: string | null;
  instrument_id: string | null;
  code_label: string;
  title: string;
  citation: string | null;
  neutral_citation: string | null;
  decision_year: number | null;
  status: string;
  authority_score: number;
  editorial_review_state: string;
  r2_key: string;
  revision_id: string;
  source_hash: string;
  revision_review_state: string;
}

interface NodeMetaRow {
  release_id: string;
  node_id: string;
  slug: string;
  node_type: string;
  parent_id: string | null;
  instrument_id: string | null;
  title: string;
  code_label: string;
}

export interface GraphEdgeRow {
  source_id: string;
  target_id: string;
  rel_type: string;
  label: string | null;
  review_state: string;
}

const NODE_COLUMNS = `ar.release_id AS release_id, rn.node_id, rn.node_type, rn.slug,
  rn.parent_id, rn.instrument_id, rn.code_label, rn.title, rn.citation, rn.neutral_citation,
  rn.decision_year, rn.status, rn.authority_score, rn.editorial_review_state, rn.r2_key,
  rn.revision_id, lr.source_hash, lr.editorial_review_state AS revision_review_state`;

export const PILOT_INSTRUMENT_SLUGS: Record<string, string> = {
  IN_CEN_1872_09: "indian-contract-act-1872",
};

/**
 * Pure derivation of a public URL from a release-node row.
 */
export function deriveCanonicalPath(row: {
  node_type: string;
  slug: string;
  instrument_id?: string | null;
}): string {
  if (row.node_type === "INSTRUMENT") return `/acts/${row.slug}`;
  if (row.node_type === "CASE") return `/cases/${row.slug}`;
  const actSlug = PILOT_INSTRUMENT_SLUGS[row.instrument_id ?? "IN_CEN_1872_09"] ?? "indian-contract-act-1872";
  const shortSlug = row.slug.startsWith(`${actSlug}-`) ? row.slug.slice(actSlug.length + 1) : row.slug;
  if (row.node_type === "SUB_CLAUSE") {
    const match = /^(section-[0-9]+[a-z]*)-((?:clause|sub-section|explanation|exception|paragraph|proviso)-[a-z0-9-]+)$/.exec(
      shortSlug
    );
    if (match) return `/acts/${actSlug}/${match[1]}/${match[2]}`;
  }
  return `/acts/${actSlug}/${shortSlug}`;
}

export interface CanonicalPathMap {
  byId: Map<string, string>;
  bySlug: Map<string, { node_id: string; canonical_path: string }>;
  actSlugByInstrument: Map<string, string>;
}

function buildPathMap(nodes: NodeMetaRow[]): CanonicalPathMap {
  const byId = new Map<string, string>();
  const bySlug = new Map<string, { node_id: string; canonical_path: string }>();
  const actSlugByInstrument = new Map<string, string>();
  for (const node of nodes) {
    if (node.node_type === "INSTRUMENT") {
      actSlugByInstrument.set(node.node_id, node.slug);
    }
  }
  for (const node of nodes) {
    const path = deriveCanonicalPath(node);
    byId.set(node.node_id, path);
    bySlug.set(node.slug, { node_id: node.node_id, canonical_path: path });
  }
  return { byId, bySlug, actSlugByInstrument };
}

export interface ConnectedNodeLink {
  node_id: string;
  title: string;
  code_label: string;
  node_type: string;
  slug: string;
  rel_type: string;
  label: string | null;
  direction: "outgoing" | "incoming" | "self";
  canonical_path: string;
}

export interface Breadcrumb {
  node_id: string;
  title: string;
  code_label: string;
  node_type: string;
  slug: string;
  canonical_path: string;
}

function isPublicEdge(edge: GraphEdgeRow): boolean {
  if (!(TREATMENT_RELS as readonly string[]).includes(edge.rel_type)) return true;
  return edge.review_state === "VERIFIED";
}

function buildConnectedNodes(
  row: ReleaseNodeRow,
  edges: GraphEdgeRow[],
  paths: CanonicalPathMap,
  nodesById: Map<string, NodeMetaRow>
): ConnectedNodeLink[] {
  const linked: ConnectedNodeLink[] = [];
  for (const edge of edges) {
    if (!isPublicEdge(edge)) continue;
    const neighborId = edge.source_id === row.node_id ? edge.target_id : edge.source_id;
    const neighbor = nodesById.get(neighborId);
    if (!neighbor) continue;
    linked.push({
      node_id: neighbor.node_id,
      title: neighbor.title,
      code_label: neighbor.code_label,
      node_type: neighbor.node_type,
      slug: neighbor.slug,
      rel_type: edge.rel_type,
      label: edge.label,
      direction: edge.source_id === row.node_id ? "outgoing" : "incoming",
      canonical_path: paths.byId.get(neighbor.node_id) ?? `/acts/${neighbor.slug}`,
    });
  }
  return linked;
}

function buildBreadcrumbs(
  row: ReleaseNodeRow,
  paths: CanonicalPathMap,
  nodesById: Map<string, NodeMetaRow>
): Breadcrumb[] {
  const chain: NodeMetaRow[] = [];
  const rowMeta = nodesById.get(row.node_id);
  if (rowMeta) chain.push(rowMeta);
  let currentId = row.parent_id;
  for (let depth = 0; depth < 10 && currentId; depth += 1) {
    const parent = nodesById.get(currentId);
    if (!parent) break;
    chain.push(parent);
    currentId = parent.parent_id;
  }
  chain.reverse();
  return chain.map((item) => ({
    node_id: item.node_id,
    title: item.title,
    code_label: item.code_label,
    node_type: item.node_type,
    slug: item.slug,
    canonical_path: paths.byId.get(item.node_id) ?? `/acts/${item.slug}`,
  }));
}

export interface NodeContentResult {
  release_id: string;
  meta: {
    node_id: string;
    revision_id: string;
    r2_key: string;
    source_hash: string;
    editorial_review_state: string;
  };
  data: Record<string, unknown>;
  connectedNodes: ConnectedNodeLink[];
}

async function materializeNodeContent(
  row: ReleaseNodeRow,
  paths: CanonicalPathMap,
  nodesById: Map<string, NodeMetaRow>,
  edges: GraphEdgeRow[]
): Promise<NodeContentResult> {
  let content: Record<string, unknown>;
  try {
    // Immutable R2 fetches stay parallel even when a page needs more than one object.
    const [fetched] = await Promise.all([readR2Json(row.r2_key)]);
    if (!fetched) {
      throw new Error(`R2 object missing for ${row.node_id}`);
    }
    if (!row.r2_key.endsWith(`/${row.source_hash}.json`) ||
        (fetched.node_id ?? fetched.nodeId) !== row.node_id ||
        (fetched.node_type !== undefined && fetched.node_type !== row.node_type)) {
      throw new Error("Node identity mismatch");
    }
    content = fetched;
  } catch (error) {
    if (error instanceof Error && error.message.startsWith("R2 object missing")) {
      throw error;
    }
    throw new Error(`Node content is not valid JSON for ${row.node_id}`);
  }

  const editorialVerified =
    row.editorial_review_state === "VERIFIED" && row.revision_review_state === "VERIFIED";
  if (!editorialVerified) {
    // Allow only source fields on a revision awaiting editorial review.
    const allowed = new Set(["bareAct", "code_label", "coverage_notice", "instrument_id",
      "child_kind", "legal_marker", "sort_order", "prevSibling", "nextSibling",
      "node_id", "node_type", "parent_id", "provenance", "slug", "source_heading", "status", "title"]);
    content = Object.fromEntries(Object.entries(content).filter(([key]) => allowed.has(key)));
  }
  const publicContent = filterUnverified(content) as Record<string, unknown>;
  if (!publicContent) throw new Error("Non-public node payload");
  for (const prop of ["prevSibling", "nextSibling"]) {
    if (!(prop in publicContent)) continue;
    const saved = publicContent[prop] as {node_id?: string} | null;
    const sibling = saved?.node_id && nodesById.get(saved.node_id);
    publicContent[prop] = sibling && sibling.node_type === "SUB_CLAUSE" && sibling.parent_id === row.parent_id
      ? {node_id: sibling.node_id, code_label: sibling.code_label, slug: sibling.slug,
         title: sibling.title, canonical_path: paths.byId.get(sibling.node_id)} : null;
  }
  const connectedNodes = buildConnectedNodes(row, edges, paths, nodesById);

  // Public Connected Nodes always come from verified-only public edges, never raw JSON fixtures.
  publicContent.connectedNodes = connectedNodes;
  if (publicContent.dropboxes && typeof publicContent.dropboxes === "object") {
    const dropboxes = publicContent.dropboxes as Record<string, unknown>;
    if ("connectedNodes" in dropboxes) {
      dropboxes.connectedNodes = connectedNodes;
    }
  }
  publicContent.canonical_path = paths.byId.get(row.node_id) ?? null;
  publicContent.breadcrumbs = buildBreadcrumbs(row, paths, nodesById);

  return {
    release_id: row.release_id,
    meta: {
      node_id: row.node_id,
      revision_id: row.revision_id,
      r2_key: row.r2_key,
      source_hash: row.source_hash,
      editorial_review_state: row.editorial_review_state,
    },
    data: publicContent,
    connectedNodes,
  };
}

interface TargetSpec {
  nodeId?: string;
  slugCandidates?: string[];
  nodeTypes?: string[];
  actSlug?: string;
  provisionCandidates?: string[];
}

function buildPredicate(spec: TargetSpec): { joins: string; where: string; bindings: unknown[] } {
  const bindings: unknown[] = [];
  const add = (value: unknown): string => {
    bindings.push(value);
    return `?${bindings.length}`;
  };
  let joins = "";
  if (spec.actSlug) {
    const placeholder = add(spec.actSlug);
    joins += ` JOIN release_nodes AS act ON act.release_id = ar.release_id AND act.node_type = 'INSTRUMENT' AND act.slug = ${placeholder} AND act.node_id = rn.instrument_id`;
  }
  if (spec.provisionCandidates && spec.provisionCandidates.length > 0) {
    const placeholders = spec.provisionCandidates.map((value) => add(value)).join(", ");
    joins += ` JOIN release_nodes AS prov ON prov.release_id = ar.release_id AND prov.node_id = rn.parent_id AND prov.node_type = 'PROVISION' AND prov.slug IN (${placeholders})`;
  }
  const conditions: string[] = [visibleNode("rn")];
  if (spec.nodeId) conditions.push(`rn.node_id = ${add(spec.nodeId)}`);
  if (spec.slugCandidates && spec.slugCandidates.length > 0) {
    conditions.push(`rn.slug IN (${spec.slugCandidates.map((value) => add(value)).join(", ")})`);
  }
  if (spec.nodeTypes && spec.nodeTypes.length > 0) {
    conditions.push(`rn.node_type IN (${spec.nodeTypes.map((value) => add(value)).join(", ")})`);
  }
  if (conditions.length === 1) {
    throw new Error("TargetSpec requires at least one identifier predicate");
  }
  return { joins, where: conditions.join(" AND "), bindings };
}

function buildTargetSql(spec: TargetSpec): { sql: string; bindings: unknown[] } {
  const { joins, where, bindings } = buildPredicate(spec);
  const sql = `SELECT ${NODE_COLUMNS}
    FROM active_release AS ar
    JOIN release_nodes AS rn ON rn.release_id = ar.release_id
    JOIN legal_revisions AS lr ON lr.revision_id = rn.revision_id AND lr.node_id = rn.node_id
    ${joins}
    WHERE ar.id = 1 AND ${where}
      AND (rn.node_type != 'CASE' OR lr.editorial_review_state = 'VERIFIED')
    LIMIT 1`;
  return { sql, bindings };
}

function buildEdgesSql(spec: TargetSpec): { sql: string; bindings: unknown[] } {
  const { joins, where, bindings } = buildPredicate(spec);
  const half = (column: "source_id" | "target_id"): string => `SELECT re.source_id, re.target_id, re.rel_type, re.label, re.review_state
    FROM active_release AS ar
    JOIN release_nodes AS rn ON rn.release_id = ar.release_id
    ${joins}
    JOIN release_edges AS re ON re.release_id = ar.release_id AND re.${column} = rn.node_id
    WHERE ar.id = 1 AND ${where} AND ${TREATMENT_FILTER_SQL}`;
  return { sql: `${half("source_id")} UNION ALL ${half("target_id")} LIMIT ${SNAPSHOT_FETCH}`, bindings };
}

// One reader page only needs its ancestors, neighbours and same-parent
// sub-clauses. Resolve this set in the same release batch as the target.
function buildPageMetaSql(spec: TargetSpec): { sql: string; bindings: unknown[] } {
  const { joins, where, bindings } = buildPredicate(spec);
  const sql = `WITH RECURSIVE focus AS MATERIALIZED (
    SELECT rn.release_id, rn.node_id, rn.node_type, rn.parent_id, rn.instrument_id
    FROM active_release ar JOIN release_nodes rn ON rn.release_id=ar.release_id ${joins}
    WHERE ar.id=1 AND ${where} LIMIT 1
  ), ancestors(release_id, node_id, parent_id, depth) AS (
    SELECT release_id, node_id, parent_id, 0 FROM focus
    UNION ALL
    SELECT p.release_id, p.node_id, p.parent_id, a.depth+1
    FROM ancestors a JOIN release_nodes p ON p.release_id=a.release_id AND p.node_id=a.parent_id
    WHERE a.depth < 10
  ), wanted(release_id, node_id) AS (
    SELECT release_id, node_id FROM ancestors
    UNION SELECT release_id, instrument_id FROM focus
    UNION SELECT f.release_id, t.target_id FROM focus f CROSS JOIN release_edges t
      WHERE t.release_id=f.release_id AND t.source_id=f.node_id
    UNION SELECT f.release_id, t.source_id FROM focus f CROSS JOIN release_edges t
      WHERE t.release_id=f.release_id AND t.target_id=f.node_id
    UNION SELECT f.release_id, t.node_id FROM focus f CROSS JOIN release_nodes t
      WHERE f.node_type='SUB_CLAUSE' AND t.release_id=f.release_id
        AND t.parent_id=f.parent_id AND t.node_type='SUB_CLAUSE'
  )
  SELECT rn.release_id, rn.node_id, rn.slug, rn.node_type, rn.parent_id,
    rn.instrument_id, rn.title, rn.code_label
  FROM wanted w CROSS JOIN release_nodes rn WHERE rn.release_id=w.release_id
    AND rn.node_id=w.node_id AND ${visibleNode("rn")} LIMIT ${SNAPSHOT_FETCH}`;
  return { sql, bindings };
}

export interface NodePageData {
  row: ReleaseNodeRow;
  content: NodeContentResult;
  breadcrumbs: Breadcrumb[];
  parentPath: string | null;
  actSlug: string | null;
}

/**
 * The single D1 read path for every API node and SSR node page: one
 * env.DB.batch([target, active node metadata, targeted public edges]) call,
 * then parallel immutable R2 reads. No lookup is repeated by page helpers.
 */
async function getNodePageDataBatch(spec: TargetSpec): Promise<NodePageData | null> {
  const db = getDb();
  const target = buildTargetSql(spec);
  const edgeSql = buildEdgesSql(spec);
  const metadata = buildPageMetaSql(spec);
  const results = await db.batch([
    db.prepare(target.sql).bind(...target.bindings),
    db.prepare(metadata.sql).bind(...metadata.bindings),
    db.prepare(edgeSql.sql).bind(...edgeSql.bindings),
  ]);
  const row = ((results[0]?.results as ReleaseNodeRow[] | undefined) ?? [])[0];
  const nodeRows = (results[1]?.results as NodeMetaRow[] | undefined) ?? [];
  const rawEdges = (results[2]?.results as GraphEdgeRow[] | undefined) ?? [];
  requireComplete(nodeRows, rawEdges);
  const releaseId = row?.release_id ?? nodeRows[0]?.release_id ?? null;
  if (releaseId) setActiveReleaseTelemetry(releaseId);
  if (!row) return null;

  const seenEdges = new Set<string>();
  const edges: GraphEdgeRow[] = [];
  for (const edge of rawEdges) {
    const key = `${edge.source_id}|${edge.target_id}|${edge.rel_type}`;
    if (seenEdges.has(key)) continue;
    seenEdges.add(key);
    edges.push(edge);
  }
  const paths = buildPathMap(nodeRows);
  const nodesById = new Map(nodeRows.map((node) => [node.node_id, node]));
  const content = await materializeNodeContent(row, paths, nodesById, edges);
  const breadcrumbs = buildBreadcrumbs(row, paths, nodesById);
  const parentPath = row.parent_id ? (paths.byId.get(row.parent_id) ?? null) : null;
  const instrumentId = row.instrument_id ?? "IN_CEN_1872_09";
  return {
    row,
    content,
    breadcrumbs,
    parentPath,
    actSlug: paths.actSlugByInstrument.get(instrumentId) ?? null,
  };
}

export async function getNodeContent(nodeId: string): Promise<NodeContentResult | null> {
  const page = await getNodePageDataBatch({ nodeId });
  return page ? page.content : null;
}

export async function getActPageDataBySlug(actSlug: string): Promise<NodePageData | null> {
  return getNodePageDataBatch({ slugCandidates: [actSlug], nodeTypes: ["INSTRUMENT"] });
}

export async function getActChildPageData(
  actSlug: string,
  nodeSlug: string,
  nodeTypes: string[]
): Promise<NodePageData | null> {
  return getNodePageDataBatch({
    slugCandidates: [nodeSlug, `${actSlug}-${nodeSlug}`],
    nodeTypes,
    actSlug,
  });
}

export async function getActSubPageData(
  actSlug: string,
  provisionSlug: string,
  subSlug: string
): Promise<NodePageData | null> {
  const provisionCandidates = [provisionSlug, `${actSlug}-${provisionSlug}`];
  const subCandidates = [
    subSlug,
    `${actSlug}-${subSlug}`,
    `${provisionSlug}-${subSlug}`,
    `${actSlug}-${provisionSlug}-${subSlug}`,
  ];
  // Legacy compact aliases: /section-2/2d and /section-2/2(d) resolve to the
  // frozen sub-clause slug (section-2-clause-d). Keep this generic for any
  // numbered clause / lettered sub-clause in the canonical route.
  const aliasMatch = /^(\d+[A-Za-z]?)(?:\(([0-9A-Za-z]+)\))?$/.exec(subSlug);
  if (aliasMatch) {
    const clauseSuffix = aliasMatch[2]
      ? aliasMatch[2].toLowerCase()
      : aliasMatch[1].slice(-1).toLowerCase();
    if (clauseSuffix) {
      const aliasSlug = `clause-${clauseSuffix}`;
      subCandidates.push(
        aliasSlug,
        `${actSlug}-${provisionSlug}-${aliasSlug}`,
        `${actSlug}-${aliasSlug}`,
      );
    }
  }
  return getNodePageDataBatch({
    slugCandidates: Array.from(new Set(subCandidates)),
    nodeTypes: ["SUB_CLAUSE"],
    actSlug,
    provisionCandidates: Array.from(new Set(provisionCandidates)),
  });
}

export async function getCasePageDataBySlug(caseSlug: string): Promise<NodePageData | null> {
  if (!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(caseSlug) || caseSlug.length > 150) return null;
  const canonical = await getNodePageDataBatch({ slugCandidates: [caseSlug], nodeTypes: ["CASE"] });
  if (canonical) return canonical;
  const alias = await getDb().prepare("SELECT node_id FROM node_slug_aliases WHERE slug = ?1").bind(caseSlug).first<{ node_id: string }>();
  return alias ? getNodePageDataBatch({ nodeId: alias.node_id, nodeTypes: ["CASE"] }) : null;
}

export interface GraphNodeRow {
  node_id: string;
  node_type: string;
  slug: string;
  code_label: string;
  title: string;
  citation: string | null;
  status: string;
  authority_score: number;
  parent_id: string | null;
  instrument_id: string | null;
  canonical_path: string;
  has_subclauses: boolean;
}

export interface PublicGraph {
  release_id: string | null;
  nodes: GraphNodeRow[];
  edges: GraphEdgeRow[];
}

const GRAPH_NODES_SQL = `SELECT ar.release_id AS release_id, rn.node_id, rn.node_type, rn.slug,
  rn.code_label, rn.title, rn.citation, rn.status, rn.authority_score, rn.parent_id, rn.instrument_id
  FROM active_release AS ar
  JOIN release_nodes AS rn ON rn.release_id = ar.release_id
  WHERE ar.id = 1 AND ${visibleNode("rn")}
  ORDER BY rn.sort_order ASC, rn.node_id ASC LIMIT ${SNAPSHOT_FETCH}`;

const GRAPH_EDGES_SQL = `SELECT re.source_id, re.target_id, re.rel_type, re.label, re.review_state
  FROM active_release AS ar
  JOIN release_edges AS re ON re.release_id = ar.release_id
  WHERE ar.id = 1 AND ${TREATMENT_FILTER_SQL} LIMIT ${SNAPSHOT_FETCH}`;

export async function getPublicGraph(): Promise<PublicGraph> {
  const db = getDb();
  const results = await db.batch([db.prepare(GRAPH_NODES_SQL), db.prepare(GRAPH_EDGES_SQL)]);
  const nodeRows = (results[0]?.results as Array<
    Omit<GraphNodeRow, "canonical_path" | "has_subclauses"> & { release_id: string }
  > | undefined) ?? [];
  const edges = (results[1]?.results as GraphEdgeRow[] | undefined) ?? [];
  requireComplete(nodeRows, edges);
  const releaseId = nodeRows[0]?.release_id ?? null;
  if (releaseId) setActiveReleaseTelemetry(releaseId);
  const paths = buildPathMap(
    nodeRows.map((node) => ({
      release_id: node.release_id,
      node_id: node.node_id,
      slug: node.slug,
      node_type: node.node_type,
      parent_id: node.parent_id,
      instrument_id: node.instrument_id,
      title: node.title,
      code_label: node.code_label,
    }))
  );
  const publicEdges = edges.filter((edge) => paths.byId.has(edge.source_id) && paths.byId.has(edge.target_id));
  const compoundParents = new Set(
    publicEdges.filter((edge) => edge.rel_type === "SUB_CLAUSE").map((edge) => edge.target_id)
  );
  return {
    release_id: releaseId,
    nodes: nodeRows.map((node) => ({
      ...node,
      canonical_path: paths.byId.get(node.node_id) ?? `/acts/${node.slug}`,
      has_subclauses: compoundParents.has(node.node_id),
    })),
    edges: publicEdges,
  };
}

export interface GraphEgoResult {
  center: string;
  nodes: Array<{
    node_id: string;
    slug: string;
    node_type: string;
    code_label: string;
    title: string;
    citation: string | null;
    status: string;
    authority_score: number;
  }>;
  edges: GraphEdgeRow[];
  capped_at: number;
  truncated: boolean;
  /** Total eligible neighbours not on this page (flagged requests only). */
  paged_out?: number;
}

const EGO_CENTER_SQL = `SELECT ar.release_id AS release_id, rn.node_id, rn.slug, rn.node_type,
  rn.code_label, rn.title, rn.citation, rn.status, rn.authority_score
  FROM active_release AS ar
  JOIN release_nodes AS rn ON rn.release_id = ar.release_id
  WHERE ar.id = 1 AND rn.node_id = ?1
    AND ${visibleNode("rn")}
  LIMIT 1`;

export interface GraphEgoFlags {
  includeCases?: boolean;
  includeCross?: boolean;
  expandSubclauses?: boolean;
}

type EgoNode = GraphEgoResult["nodes"][number];
type EgoPageRow = { kind: 0; payload: number } | { kind: 1 | 2; payload: string };

export function graphEgoPageSql(flags: GraphEgoFlags): string {
  const active = "(SELECT release_id FROM active_release WHERE id = 1)";
  const filter = TREATMENT_FILTER_SQL + (flags.includeCross === false ? " AND re.rel_type <> 'CROSS_REF'" : "");
  const byAuthority = flags.expandSubclauses !== undefined;
  // Omitted expansion keeps the 5A traversal: outgoing, then incoming, each in
  // the existing adjacency indexes' relation/rowid order. Explicit bloom ranks
  // direct children first, then authority descending and canonical ID ascending.
  const adjacent = (direction: 0 | 1) => {
    const [side, other] = direction === 0 ? ["source", "target"] : ["target", "source"];
    return `SELECT re.${other}_id AS node_id${byAuthority ? "" : `,
        printf('${direction}%s:%020lld', re.rel_type, re.rowid) AS legacy_order`}
      FROM release_edges AS re INDEXED BY idx_rel_edges_${side}
      WHERE re.release_id = ${active} AND re.${side}_id = ?1 AND re.${other}_id <> ?1
        AND ${filter}`;
  };
  const selectedEdges = (direction: 0 | 1) => {
    const [side, other] = direction === 0 ? ["source", "target"] : ["target", "source"];
    return `SELECT 2 AS kind, json_object('source_id', re.source_id, 'target_id', re.target_id,
        'rel_type', re.rel_type, 'label', re.label, 'review_state', re.review_state) AS payload,
        ${direction} AS sort_group, 0 AS sort_score, printf('%s:%020lld', re.rel_type, re.rowid) AS sort_key
      FROM visible CROSS JOIN release_edges AS re
      WHERE re.release_id = ${active} AND re.${side}_id = ?1 AND re.${other}_id = visible.node_id
        ${direction === 1 ? "AND visible.node_id <> ?1" : ""} AND ${filter}`;
  };

  // Only compact IDs/rank data are gathered from the two indexed adjacency
  // ranges. Exact unique counts and authority ranking still visit those ranges;
  // node payloads and edge detail probes are bounded by the SQL page, not D1
  // result trimming in JS. No schema or release export changes are needed.
  return `WITH incident AS (${adjacent(0)} UNION ALL ${adjacent(1)}),
    distinct_neighbors AS (
      SELECT node_id${byAuthority ? "" : ", MIN(legacy_order) AS legacy_order"}
      FROM incident GROUP BY node_id
    ), candidates AS MATERIALIZED (
      SELECT ids.node_id,
        ${flags.expandSubclauses ? "CASE WHEN nb.node_type = 'SUB_CLAUSE' AND nb.parent_id = ?1 THEN 0 ELSE 1 END" : "0"} AS sort_group,
        ${byAuthority ? "nb.authority_score" : "0"} AS sort_score,
        ${byAuthority ? "ids.node_id" : "ids.legacy_order"} AS sort_key
      FROM distinct_neighbors AS ids
      CROSS JOIN release_nodes AS nb
      WHERE nb.release_id = ${active} AND nb.node_id = ids.node_id
        AND ${visibleNode("nb")}
        ${flags.includeCases === false ? "AND nb.node_type <> 'CASE'" : ""}
        ${flags.expandSubclauses === false ? "AND nb.node_type <> 'SUB_CLAUSE'" : ""}
    ), page AS MATERIALIZED (
      SELECT node_id, sort_group, sort_score, sort_key FROM candidates
      ORDER BY sort_group, sort_score DESC, sort_key LIMIT ?2 OFFSET ?3
    ), visible AS MATERIALIZED (SELECT node_id FROM page UNION ALL SELECT ?1)
    SELECT 0 AS kind, COUNT(*) AS payload, 0 AS sort_group, 0 AS sort_score, '' AS sort_key FROM candidates
    UNION ALL
    SELECT 1, json_object('node_id', nb.node_id, 'slug', nb.slug, 'node_type', nb.node_type,
        'code_label', nb.code_label, 'title', nb.title, 'citation', nb.citation,
        'status', nb.status, 'authority_score', nb.authority_score), page.sort_group, page.sort_score, page.sort_key
      FROM page CROSS JOIN release_nodes AS nb
      WHERE nb.release_id = ${active} AND nb.node_id = page.node_id
    UNION ALL ${selectedEdges(0)}
    UNION ALL ${selectedEdges(1)}
    ORDER BY kind, sort_group, sort_score DESC, sort_key`;
}

export async function getGraphEgo(
  nodeId: string, limit: number, offset: number, flags: GraphEgoFlags = {}
): Promise<GraphEgoResult | null> {
  const db = getDb();
  const [centerResult, pageResult] = await db.batch([
    db.prepare(EGO_CENTER_SQL).bind(nodeId),
    db.prepare(graphEgoPageSql(flags)).bind(nodeId, Math.min(limit, MAX_GRAPH_NODES) - 1, offset),
  ]);
  const center = centerResult.results[0] as (EgoNode & { release_id: string }) | undefined;
  if (!center) return null;
  const { release_id, ...centerNode } = center;
  setActiveReleaseTelemetry(release_id);
  const nodes: EgoNode[] = [centerNode];
  const edges: GraphEdgeRow[] = [];
  let total = 0;
  for (const row of pageResult.results as EgoPageRow[]) {
    if (row.kind === 0) total = row.payload;
    else if (row.kind === 1) nodes.push(JSON.parse(row.payload) as EgoNode);
    else edges.push(JSON.parse(row.payload) as GraphEdgeRow);
  }
  const returned = nodes.length - 1;
  return {
    center: nodeId,
    nodes,
    edges,
    capped_at: MAX_GRAPH_NODES,
    truncated: total - returned > offset,
    ...(Object.keys(flags).length ? { paged_out: total - returned } : {}),
  };
}

export interface ManifestResult {
  release_id: string;
  instrument_id: string;
  manifest: Record<string, unknown>;
  meta: { r2_key: string; manifest_hash: string };
}

const MANIFEST_SQL = `SELECT rm.release_id, rm.instrument_id, rm.r2_key, rm.manifest_hash
  FROM active_release AS ar
  JOIN release_manifests AS rm ON rm.release_id = ar.release_id AND rm.instrument_id = ?1
  WHERE ar.id = 1
  LIMIT 1`;

export async function getManifestForInstrument(instrumentId: string): Promise<ManifestResult | null> {
  const db = getDb();
  // Resolve membership, revision review and treatment proof in the same
  // release snapshot as the manifest key. Raw R2 flags alone can be stale.
  const [head, members, relations] = await db.batch<Record<string, unknown>>([
    db.prepare(MANIFEST_SQL).bind(instrumentId),
    db.prepare(`SELECT rn.node_id, rn.revision_id, rn.r2_key, rn.node_type, rn.slug, rn.title
        FROM active_release ar JOIN release_nodes rn ON rn.release_id = ar.release_id
        WHERE ar.id = 1 AND rn.instrument_id = ?1 AND ${visibleNode("rn")} LIMIT ${SNAPSHOT_FETCH}`).bind(instrumentId),
    db.prepare(`SELECT re.source_id, re.target_id, re.rel_type
        FROM active_release ar JOIN release_nodes rn ON rn.release_id = ar.release_id
        JOIN release_edges re ON re.release_id = rn.release_id AND re.source_id = rn.node_id
        WHERE ar.id = 1 AND rn.instrument_id = ?1 AND ${TREATMENT_FILTER_SQL} LIMIT ${SNAPSHOT_FETCH}`).bind(instrumentId),
  ]);
  requireComplete(members.results, relations.results);
  const row = head.results[0] as ManifestResult["meta"] & {release_id: string; instrument_id: string} | undefined;
  if (!row) return null;
  setActiveReleaseTelemetry(row.release_id);
  if (row.r2_key !== `acts/${instrumentId}/manifests/${row.manifest_hash}.json`) {
    throw new Error("Manifest digest mismatch");
  }
  const manifest = await readR2Json(row.r2_key);
  if (!manifest || manifest.release_id !== row.release_id || manifest.instrument_id !== instrumentId
      || !Array.isArray(manifest.nodes) || !Array.isArray(manifest.edges)) {
    throw new Error("Manifest identity mismatch");
  }
  const visible = new Map(members.results.map(node => [node.node_id, node]));
  if (!visible.has(instrumentId)) return null;
  const present = new Set<string>();
  const nodes = (manifest.nodes as Record<string, unknown>[]).flatMap(node => {
    const id = node.node_id;
    const member = visible.get(id);
    if (typeof id !== "string" || !member) return [];
    if (present.has(id) || ["revision_id", "r2_key", "node_type", "slug", "title"].some(
      k => member[k] !== node[k])) throw new Error("Manifest member mismatch");
    if (typeof node.source_hash !== "string" || !/^[a-f0-9]{64}$/.test(node.source_hash)
        || !String(node.r2_key).endsWith(`/${node.source_hash}.json`)) throw new Error("Invalid member hash");
    present.add(id);
    return [{node_id: id, revision_id: node.revision_id, node_type: node.node_type,
      r2_key: node.r2_key, slug: node.slug, title: node.title, source_hash: node.source_hash, canonical_path: deriveCanonicalPath({
      node_type: String(node.node_type), slug: String(node.slug),
      instrument_id: node.node_type === "CASE" ? null : instrumentId,
    })}];
  });
  if (visible.size !== present.size) throw new Error("Missing manifest member");
  const edgeKey = (edge: Record<string, unknown>) => JSON.stringify([edge.source_id, edge.target_id, edge.rel_type]);
  const approved = new Set(relations.results.map(edgeKey));
  manifest.edges = (manifest.edges as Record<string, unknown>[]).filter(edge =>
    edge.review_state === "VERIFIED" && present.has(String(edge.source_id))
    && present.has(String(edge.target_id)) && approved.has(edgeKey(edge)))
    .map(({source_id, target_id, rel_type, review_state}) => ({source_id, target_id, rel_type, review_state}));
  if (manifest.counts) {
    const count = (type: string) => members.results.filter(row => row.node_type === type).length;
    manifest.counts = {total: nodes.length, cases: count("CASE"), statutory: nodes.length - count("CASE"),
      instrument: count("INSTRUMENT"), divisions: count("DIVISION"), provisions: count("PROVISION"),
      sub_clauses: count("SUB_CLAUSE")};
  }
  manifest.nodes = nodes;
  return {
    release_id: row.release_id,
    instrument_id: row.instrument_id,
    manifest,
    meta: { r2_key: row.r2_key, manifest_hash: row.manifest_hash },
  };
}
