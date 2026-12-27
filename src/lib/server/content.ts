import { env } from "cloudflare:workers";
import { PUBLIC_EDGES_SQL } from "../search";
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
const TREATMENT_RELS = ["INTERPRETS", "FOLLOWS", "DISTINGUISHES", "OVERRULES", "STRUCK_DOWN"] as const;

const FILTER_TREATMENT_SQL = TREATMENT_RELS.map((rel) => `'${rel}'`).join(", ");

export function getBindings(): AppBindings {
  return env as unknown as AppBindings;
}

/** Instrumented D1 handle used by every server loader and API route. */
export function getDb(): D1Database {
  return instrumentDatabase(getBindings().DB);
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

export async function readR2Json(key: string): Promise<Record<string, unknown> | null> {
  const bindings = getBindings();
  if (!bindings.CONTENT_BUCKET) return null;
  const object = await bindings.CONTENT_BUCKET.get(key);
  if (!object) return null;
  return JSON.parse(await object.text()) as Record<string, unknown>;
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

const RELEASE_NODE_SELECT = `SELECT ar.release_id AS release_id, rn.node_id, rn.node_type, rn.slug,
  rn.parent_id, rn.instrument_id, rn.code_label, rn.title, rn.citation, rn.neutral_citation,
  rn.decision_year, rn.status, rn.authority_score, rn.editorial_review_state, rn.r2_key,
  rn.revision_id, lr.source_hash, lr.editorial_review_state AS revision_review_state
  FROM active_release AS ar
  JOIN release_nodes AS rn ON rn.release_id = ar.release_id
  JOIN legal_revisions AS lr ON lr.revision_id = rn.revision_id AND lr.node_id = rn.node_id
  WHERE ar.id = 1`;

export async function getReleaseNodeById(db: D1Database, nodeId: string): Promise<ReleaseNodeRow | null> {
  const row = await db
    .prepare(`${RELEASE_NODE_SELECT} AND rn.node_id = ?1 LIMIT 1`)
    .bind(nodeId)
    .first<ReleaseNodeRow>();
  if (row) setActiveReleaseTelemetry(row.release_id);
  return row;
}

export async function getReleaseNodeBySlug(db: D1Database, slug: string): Promise<ReleaseNodeRow | null> {
  const row = await db
    .prepare(`${RELEASE_NODE_SELECT} AND rn.slug = ?1 LIMIT 1`)
    .bind(slug)
    .first<ReleaseNodeRow>();
  if (row) setActiveReleaseTelemetry(row.release_id);
  return row;
}

export async function getReleaseNodeBySlugAndType(
  db: D1Database,
  slug: string,
  nodeTypes: string[]
): Promise<ReleaseNodeRow | null> {
  const placeholders = nodeTypes.map((_, i) => `?${i + 2}`).join(", ");
  const row = await db
    .prepare(`${RELEASE_NODE_SELECT} AND rn.slug = ?1 AND rn.node_type IN (${placeholders}) LIMIT 1`)
    .bind(slug, ...nodeTypes)
    .first<ReleaseNodeRow>();
  if (row) setActiveReleaseTelemetry(row.release_id);
  return row;
}

export const PILOT_INSTRUMENT_SLUGS: Record<string, string> = {
  IN_CEN_1872_09: "indian-contract-act-1872",
};

/**
 * Pure derivation of a public URL from a release-node row.
 * Used by the exact-identifier search route so it stays at one DB row read.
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
    const match = /^(section-[0-9]+[a-z]*)-(clause-[a-z0-9]+)$/.exec(shortSlug);
    if (match) return `/acts/${actSlug}/${match[1]}/${match[2]}`;
  }
  return `/acts/${actSlug}/${shortSlug}`;
}

export interface CanonicalPathMap {
  byId: Map<string, string>;
  bySlug: Map<string, { node_id: string; canonical_path: string }>;
  actSlugByInstrument: Map<string, string>;
}

export async function getCanonicalPaths(db: D1Database, releaseId: string): Promise<CanonicalPathMap> {
  setActiveReleaseTelemetry(releaseId);
  const { results } = await db
    .prepare(
      `SELECT node_id, slug, node_type, parent_id, instrument_id
       FROM release_nodes WHERE release_id = ?1 ORDER BY sort_order ASC, node_id ASC`
    )
    .bind(releaseId)
    .all<{
      node_id: string;
      slug: string;
      node_type: string;
      parent_id: string | null;
      instrument_id: string | null;
    }>();

  const byId = new Map<string, string>();
  const bySlug = new Map<string, { node_id: string; canonical_path: string }>();
  const actSlugByInstrument = new Map<string, string>();
  const rowsById = new Map(results.map((row) => [row.node_id, row]));
  const stripActPrefix = (actSlug: string, slug: string) =>
    slug.startsWith(`${actSlug}-`) ? slug.slice(actSlug.length + 1) : slug;

  for (const row of results) {
    if (row.node_type === "INSTRUMENT") {
      actSlugByInstrument.set(row.node_id, row.slug);
    }
  }
  for (const row of results) {
    let path: string;
    if (row.node_type === "INSTRUMENT") {
      path = `/acts/${row.slug}`;
    } else if (row.node_type === "CASE") {
      path = `/cases/${row.slug}`;
    } else {
      const instrumentId = row.instrument_id ?? "IN_CEN_1872_09";
      const actSlug = actSlugByInstrument.get(instrumentId) ?? "indian-contract-act-1872";
      const shortSlug = stripActPrefix(actSlug, row.slug);
      if (row.node_type === "SUB_CLAUSE" && row.parent_id) {
        const parent = rowsById.get(row.parent_id);
        if (parent) {
          const parentShort = stripActPrefix(actSlug, parent.slug);
          const subShort = shortSlug.startsWith(`${parentShort}-`)
            ? shortSlug.slice(parentShort.length + 1)
            : shortSlug;
          path = `/acts/${actSlug}/${parentShort}/${subShort}`;
        } else {
          path = `/acts/${actSlug}/${shortSlug}`;
        }
      } else {
        path = `/acts/${actSlug}/${shortSlug}`;
      }
    }
    byId.set(row.node_id, path);
    bySlug.set(row.slug, { node_id: row.node_id, canonical_path: path });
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

async function getConnectedNodes(
  db: D1Database,
  releaseId: string,
  nodeId: string,
  paths: CanonicalPathMap
): Promise<ConnectedNodeLink[]> {
  const { results: edges } = await db
    .prepare(PUBLIC_EDGES_SQL)
    .bind(nodeId)
    .all<{ source_id: string; target_id: string; rel_type: string; label: string | null; review_state: string }>();
  if (edges.length === 0) return [];

  const neighborIds = [...new Set(edges.map((edge) => (edge.source_id === nodeId ? edge.target_id : edge.source_id)))];
  const placeholders = neighborIds.map(() => "?").join(", ");
  const { results: nodes } = await db
    .prepare(
      `SELECT rn.node_id, rn.title, rn.code_label, rn.node_type, rn.slug
       FROM active_release AS ar
       JOIN release_nodes AS rn ON rn.release_id = ar.release_id
       WHERE ar.id = 1 AND rn.release_id = ?1 AND rn.node_id IN (${placeholders})`
    )
    .bind(releaseId, ...neighborIds)
    .all<{ node_id: string; title: string; code_label: string; node_type: string; slug: string }>();
  const nodesById = new Map(nodes.map((node) => [node.node_id, node]));

  const linked: ConnectedNodeLink[] = [];
  for (const edge of edges) {
    const neighborId = edge.source_id === nodeId ? edge.target_id : edge.source_id;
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
      direction: edge.source_id === nodeId ? "outgoing" : "incoming",
      canonical_path: paths.byId.get(neighbor.node_id) ?? `/acts/${neighbor.slug}`,
    });
  }
  return linked;
}

export interface Breadcrumb {
  node_id: string;
  title: string;
  code_label: string;
  node_type: string;
  slug: string;
  canonical_path: string;
}

async function computeBreadcrumbs(
  db: D1Database,
  row: ReleaseNodeRow,
  paths: CanonicalPathMap
): Promise<Breadcrumb[]> {
  const chain: ReleaseNodeRow[] = [row];
  let current = row;
  for (let depth = 0; depth < 10 && current.parent_id; depth += 1) {
    const parent = await getReleaseNodeById(db, current.parent_id);
    if (!parent) break;
    chain.push(parent);
    current = parent;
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

export async function getNodeContentForRow(
  db: D1Database,
  row: ReleaseNodeRow,
  paths?: CanonicalPathMap
): Promise<NodeContentResult> {
  setActiveReleaseTelemetry(row.release_id);
  const pathMap = paths ?? (await getCanonicalPaths(db, row.release_id));
  let content: Record<string, unknown>;
  try {
    const fetched = await readR2Json(row.r2_key);
    if (!fetched) {
      throw new Error(`R2 object missing for ${row.node_id}`);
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
    delete content.editorial;
    delete content.dropboxes;
    delete content.metadataGrid;
  }
  const publicContent = filterUnverified(content) as Record<string, unknown>;
  const connectedNodes = await getConnectedNodes(db, row.release_id, row.node_id, pathMap);

  // Public Connected Nodes always come from verified-only public edges, never raw JSON fixtures.
  publicContent.connectedNodes = connectedNodes;
  if (publicContent.dropboxes && typeof publicContent.dropboxes === "object") {
    const dropboxes = publicContent.dropboxes as Record<string, unknown>;
    if ("connectedNodes" in dropboxes) {
      dropboxes.connectedNodes = connectedNodes;
    }
  }
  publicContent.canonical_path = pathMap.byId.get(row.node_id) ?? null;
  publicContent.breadcrumbs = await computeBreadcrumbs(db, row, pathMap);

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

export async function getNodeContent(nodeId: string): Promise<NodeContentResult | null> {
  const db = getDb();
  const row = await getReleaseNodeById(db, nodeId);
  if (!row) return null;
  return getNodeContentForRow(db, row);
}

export interface NodePageData {
  row: ReleaseNodeRow;
  content: NodeContentResult;
  breadcrumbs: Breadcrumb[];
  parentPath: string | null;
  actSlug: string | null;
}

export async function getNodePageDataByRow(db: D1Database, row: ReleaseNodeRow): Promise<NodePageData> {
  const paths = await getCanonicalPaths(db, row.release_id);
  const content = await getNodeContentForRow(db, row, paths);

  const breadcrumbs = await computeBreadcrumbs(db, row, paths);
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

export async function getActPageDataBySlug(actSlug: string): Promise<NodePageData | null> {
  const db = getDb();
  const row = await getReleaseNodeBySlugAndType(db, actSlug, ["INSTRUMENT"]);
  if (!row) return null;
  return getNodePageDataByRow(db, row);
}

export async function getActChildPageData(
  actSlug: string,
  nodeSlug: string,
  nodeTypes: string[]
): Promise<NodePageData | null> {
  const db = getDb();
  const act = await getReleaseNodeBySlugAndType(db, actSlug, ["INSTRUMENT"]);
  if (!act) return null;
  const candidates = [nodeSlug, `${actSlug}-${nodeSlug}`];
  for (const candidate of candidates) {
    const row = await getReleaseNodeBySlugAndType(db, candidate, nodeTypes);
    if (row && row.instrument_id === act.node_id && row.node_id !== act.node_id) {
      return getNodePageDataByRow(db, row);
    }
  }
  return null;
}

export async function getActSubPageData(
  actSlug: string,
  provisionSlug: string,
  subSlug: string
): Promise<NodePageData | null> {
  const db = getDb();
  const act = await getReleaseNodeBySlugAndType(db, actSlug, ["INSTRUMENT"]);
  if (!act) return null;
  let provision: ReleaseNodeRow | null = null;
  for (const candidate of [provisionSlug, `${actSlug}-${provisionSlug}`]) {
    const row = await getReleaseNodeBySlugAndType(db, candidate, ["PROVISION"]);
    if (row && row.instrument_id === act.node_id) {
      provision = row;
      break;
    }
  }
  if (!provision) return null;

  const normalizedSub = subSlug.toLowerCase().replace(/[()]/g, "");
  const candidates = [
    subSlug,
    `${actSlug}-${subSlug}`,
    `${provision.slug}-${subSlug}`,
    `${actSlug}-${provisionSlug}-${subSlug}`,
  ];
  if (
    provision.node_id === "IN_CEN_1872_09:S2" &&
    ["2d", "2-d", "clause-d", "claused"].includes(normalizedSub)
  ) {
    candidates.push("indian-contract-act-1872-section-2-clause-d");
  }
  for (const candidate of candidates) {
    const sub = await getReleaseNodeBySlugAndType(db, candidate, ["SUB_CLAUSE"]);
    if (sub && sub.parent_id === provision.node_id) {
      return getNodePageDataByRow(db, sub);
    }
  }
  return null;
}

export async function getCasePageDataBySlug(caseSlug: string): Promise<NodePageData | null> {
  const db = getDb();
  const row = await getReleaseNodeBySlugAndType(db, caseSlug, ["CASE"]);
  if (!row) return null;
  return getNodePageDataByRow(db, row);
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

export interface GraphEdgeRow {
  source_id: string;
  target_id: string;
  rel_type: string;
  label: string | null;
  review_state: string;
}

export interface PublicGraph {
  release_id: string | null;
  nodes: GraphNodeRow[];
  edges: GraphEdgeRow[];
}

export async function getPublicGraph(): Promise<PublicGraph> {
  const db = getDb();
  const active = await getActiveRelease(db);
  if (!active) return { release_id: null, nodes: [], edges: [] };
  const paths = await getCanonicalPaths(db, active.release_id);
  const { results: nodes } = await db
    .prepare(
      `SELECT node_id, node_type, slug, code_label, title, citation, status, authority_score, parent_id, instrument_id
       FROM release_nodes WHERE release_id = ?1 ORDER BY sort_order ASC, node_id ASC`
    )
    .bind(active.release_id)
    .all<Omit<GraphNodeRow, "canonical_path" | "has_subclauses">>();
  const { results: edges } = await db
    .prepare(
      `SELECT re.source_id, re.target_id, re.rel_type, re.label, re.review_state
       FROM release_edges re
       WHERE re.release_id = ?1
         AND (re.rel_type NOT IN (${FILTER_TREATMENT_SQL}) OR re.review_state = 'VERIFIED')`
    )
    .bind(active.release_id)
    .all<GraphEdgeRow>();
  const compoundParents = new Set(
    edges.filter((edge) => edge.rel_type === "SUB_CLAUSE").map((edge) => edge.target_id)
  );
  return {
    release_id: active.release_id,
    nodes: nodes.map((node) => ({
      ...node,
      canonical_path: paths.byId.get(node.node_id) ?? `/acts/${node.slug}`,
      has_subclauses: compoundParents.has(node.node_id),
    })),
    edges,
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
}

export async function getGraphEgo(nodeId: string, limit: number, offset: number): Promise<GraphEgoResult | null> {
  const db = getDb();
  const active = await getActiveRelease(db);
  if (!active) return null;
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
    .first<GraphEgoResult["nodes"][number]>();
  if (!center) return null;

  const { results: edges } = await db
    .prepare(PUBLIC_EDGES_SQL)
    .bind(nodeId)
    .all<GraphEdgeRow>();

  const neighborIds: string[] = [];
  for (const edge of edges) {
    const neighbor = edge.source_id === nodeId ? edge.target_id : edge.source_id;
    if (neighbor !== nodeId && !neighborIds.includes(neighbor)) neighborIds.push(neighbor);
  }
  const capped = Math.min(limit, MAX_GRAPH_NODES);
  const slice = neighborIds.slice(offset, offset + Math.max(capped - 1, 0));
  const nodes = [center];
  if (slice.length > 0) {
    const placeholders = slice.map(() => "?").join(", ");
    const { results: neighbors } = await db
      .prepare(
        `SELECT rn.node_id, rn.slug, rn.node_type, rn.code_label, rn.title, rn.citation,
                rn.status, rn.authority_score
         FROM active_release AS ar
         JOIN release_nodes AS rn ON rn.release_id = ar.release_id
         WHERE ar.id = 1 AND rn.node_id IN (${placeholders})`
      )
      .bind(...slice)
      .all<GraphEgoResult["nodes"][number]>();
    nodes.push(...neighbors);
  }
  const included = new Set(nodes.map((node) => node.node_id));
  return {
    center: nodeId,
    nodes,
    edges: edges.filter((edge) => included.has(edge.source_id) && included.has(edge.target_id)),
    capped_at: MAX_GRAPH_NODES,
    truncated: neighborIds.length > offset + slice.length,
  };
}

export interface ManifestResult {
  release_id: string;
  instrument_id: string;
  manifest: Record<string, unknown>;
  meta: { r2_key: string; manifest_hash: string };
}

export async function getManifestForInstrument(instrumentId: string): Promise<ManifestResult | null> {
  const db = getDb();
  const row = await db
    .prepare(
      `SELECT rm.release_id, rm.instrument_id, rm.r2_key, rm.manifest_hash
       FROM active_release AS ar
       JOIN release_manifests AS rm ON rm.release_id = ar.release_id
       WHERE ar.id = 1 AND rm.instrument_id = ?1
       LIMIT 1`
    )
    .bind(instrumentId)
    .first<{ release_id: string; instrument_id: string; r2_key: string; manifest_hash: string }>();
  if (!row) return null;
  setActiveReleaseTelemetry(row.release_id);
  const manifest = await readR2Json(row.r2_key);
  if (!manifest) throw new Error("Manifest content is not available");
  const edges = Array.isArray(manifest.edges) ? (manifest.edges as Array<Record<string, unknown>>) : [];
  manifest.edges = edges.filter((edge) => {
    const relType = typeof edge.rel_type === "string" ? edge.rel_type : "";
    const reviewState = typeof edge.review_state === "string" ? edge.review_state : "";
    return !TREATMENT_RELS.includes(relType as (typeof TREATMENT_RELS)[number]) || reviewState === "VERIFIED";
  });
  const paths = await getCanonicalPaths(db, row.release_id);
  if (Array.isArray(manifest.nodes)) {
    manifest.nodes = (manifest.nodes as Array<Record<string, unknown>>).map((node) => ({
      ...node,
      canonical_path: typeof node.node_id === "string" ? (paths.byId.get(node.node_id) ?? null) : null,
    }));
  }
  return {
    release_id: row.release_id,
    instrument_id: row.instrument_id,
    manifest,
    meta: { r2_key: row.r2_key, manifest_hash: row.manifest_hash },
  };
}
