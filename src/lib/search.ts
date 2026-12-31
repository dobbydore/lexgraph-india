import { isCanonicalId } from "./ids";
import { visibleNode, VISIBLE_EDGE } from "./server/visibility";
/**
 * Exact-identifier router and FTS5 query sanitizer for LexGraph India.
 *
 * The router runs BEFORE any FTS5 MATCH so canonical identifiers and
 * "Section N <Act>" phrases resolve with a single indexed lookup.
 */

export interface ActAlias {
  instrumentId: string;
  title: string;
  aliases: string[];
}

/**
 * Pilot alias table. Only instruments in the active pilot appear here;
 * adding a tracked Act means adding its verified aliases and canonical ID.
 */
export const ACT_ALIASES: ActAlias[] = [
  {
    instrumentId: "IN_CEN_1872_09",
    title: "Indian Contract Act, 1872",
    aliases: [
      "ICA",
      "INDIAN CONTRACT ACT",
      "INDIAN CONTRACT ACT 1872",
      "INDIAN CONTRACT ACT, 1872",
      "IN_CEN_1872_09",
      "ACT 9 OF 1872",
    ],
  },
];

export type ExactRoute =
  | { kind: "none" }
  | { kind: "invalid" }
  | { kind: "scope_required"; section: string; candidates: string[] }
  | { kind: "node"; nodeId: string; matchedBy: "canonical_id" | "section" };

const SECTION_RE =
  /^(?:SECTION|SEC\.?|S\.?)?\s*(\d+[A-Z]*)\s*(?:\(([0-9A-Za-z]+)\))?\s*(?:(?:OF|UNDER)\s+)?(.*)$/i;
const BARE_SECTION_RE = /^(\d+[A-Z]*)(?:\(([0-9A-Za-z]+)\))?\s+(.+)$/i;
const BARE_IDENTIFIER_RE = /^(\d+[A-Z]*)(?:\(([0-9A-Za-z]+)\))?$/i;

function normalize(input: string): string {
  return input
    .replace(/[\u2018\u2019]/g, "'")
    .replace(/\s+/g, " ")
    .trim()
    .toUpperCase();
}

function matchAct(rawAct: string): ActAlias | undefined {
  const act = normalize(rawAct)
    .replace(/[.,;:]+$/g, "")
    .replace(/^THE\s+/, "")
    .trim();
  if (!act) return undefined;
  return ACT_ALIASES.find((entry) =>
    entry.aliases.some((alias) => normalize(alias).replace(/[.,;:]+$/g, "").trim() === act)
  );
}

function sectionNodeId(instrumentId: string, section: string, subClause?: string): string {
  // Section 1 has no standalone node: its text lives on the INSTRUMENT root.
  if (section === "1") return instrumentId;
  const base = `${instrumentId}:S${section}`;
  if (!subClause) return base;
  const cleaned = subClause.toUpperCase();
  if (instrumentId === "IN_CEN_1872_09" && /^\d+$/.test(cleaned)) {
    if (section === "16") return `${base}:SUB_${cleaned}`;
    if (section === "56" || section === "73") return `${base}:PARA_${cleaned}`;
  }
  return `${base}:CL_${cleaned}`;
}

/**
 * Resolve a query that names a canonical ID or a section of a known Act.
 * Returns `scope_required` when a section is named without an Act.
 */
export function routeExactQuery(raw: string): ExactRoute {
  const q = normalize(raw);
  if (!q) return { kind: "none" };

  if (isCanonicalId(q)) return { kind: "node", nodeId: q, matchedBy: "canonical_id" };
  if (/^(?:IN_|CASE_|JUR_)/.test(q)
      || /^(?:(?:SECTION|SEC\.?|S\.?)\s*)?(?:0[0-9]|1\s*\()/.test(q)) return { kind: "invalid" };

  // "Section 25 ICA", "S. 25 of the Indian Contract Act, 1872", "Section 2(d) ICA"
  let m = SECTION_RE.exec(q);
  if (m && /\b(?:SECTION|SEC|S)\b\.?/i.test(q.split(/\s+/)[0] ?? "")) {
    const section = m[1].toUpperCase();
    const sub = m[2];
    const act = matchAct(m[3] ?? "");
    if (act) {
      return {
        kind: "node",
        nodeId: sectionNodeId(act.instrumentId, section, sub),
        matchedBy: "section",
      };
    }
    if (!m[3]?.trim()) {
      return {
        kind: "scope_required",
        section: sub ? `${section}(${sub})` : section,
        candidates: ACT_ALIASES.map((a) => a.instrumentId),
      };
    }
  }

  // "25 ICA", "2(d) ICA"
  m = BARE_SECTION_RE.exec(q);
  if (m) {
    const act = matchAct(m[3]);
    if (act) {
      return {
        kind: "node",
        nodeId: sectionNodeId(act.instrumentId, m[1].toUpperCase(), m[2]),
        matchedBy: "section",
      };
    }
  }

  // Bare section / sub-clause identifier (e.g. "25", "19A", "2(d)"):
  // route through one indexed exact lookup; unknown numbers (250, 25A) return [].
  m = BARE_IDENTIFIER_RE.exec(q);
  if (m) {
    return {
      kind: "node",
      nodeId: sectionNodeId(ACT_ALIASES[0].instrumentId, m[1].toUpperCase(), m[2] ? m[2].toUpperCase() : undefined),
      matchedBy: "section",
    };
  }

  // Bare act alias -> instrument root.
  const act = matchAct(q);
  if (act) {
    return { kind: "node", nodeId: act.instrumentId, matchedBy: "section" };
  }

  return { kind: "none" };
}

/**
 * Sanitize free text for FTS5.
 * Only ASCII alphanumeric tokens survive; punctuation-only and non-Latin
 * (e.g. Devanagari-only) input produces zero tokens and MUST skip MATCH.
 */
export function sanitizeFtsQuery(raw: string): string | null {
  const tokens = raw
    .toLowerCase()
    .match(/[a-z0-9]+/g)
    ?.filter((t) => t.length > 0)
    .slice(0, 12);
  if (!tokens || tokens.length === 0) return null;
  return tokens.map((token) => `"${token}"*`).join(" AND ");
}

export const SEARCH_SQL = `-- 1. RELEASE-ISOLATED FTS5 SEARCH (single D1 round-trip)
-- Always execute exact identifier routing BEFORE calling this query.
-- Skip MATCH completely if zero tokens survive sanitization.
SELECT
  ar.release_id AS release_id,
  rn.node_id,
  rn.slug,
  rn.node_type,
  rn.code_label,
  rn.title,
  rn.citation,
  rn.status,
  rn.authority_score,
  bm25(release_search_index, 0, 0, 0, 0, 0, 10, 6, 8, 2) AS rank_score
FROM active_release AS ar
JOIN release_search_index AS f
  ON f.release_id = ar.release_id
JOIN release_nodes AS rn
  ON rn.release_id = ar.release_id
 AND rn.node_id = f.node_id
WHERE ar.id = 1
  AND release_search_index MATCH ?1
  AND ${visibleNode("rn")}
ORDER BY rank_score ASC, rn.authority_score DESC, rn.node_id ASC
LIMIT ?2;`;

export const EXACT_NODE_SQL = `SELECT
  ar.release_id AS release_id,
  rn.node_id,
  rn.slug,
  rn.node_type,
  rn.code_label,
  rn.title,
  rn.citation,
  rn.status,
  rn.authority_score
FROM active_release AS ar
JOIN release_nodes AS rn
  ON rn.release_id = ar.release_id
WHERE ar.id = 1
  AND (rn.node_id = ?1 OR rn.slug = ?1)
  AND ${visibleNode("rn")}
LIMIT 1;`;

export const PUBLIC_EDGES_SQL = `SELECT
  re.source_id,
  re.target_id,
  re.rel_type,
  re.label,
  re.review_state
FROM active_release AS ar
JOIN release_edges AS re
  ON re.release_id = ar.release_id
WHERE ar.id = 1
  AND (re.source_id = ?1 OR re.target_id = ?1)
  AND ${VISIBLE_EDGE};`;
