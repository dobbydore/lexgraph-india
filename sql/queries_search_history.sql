-- LexGraph India (SPEC v1.0) — Canonical Read Queries

-- 1. RELEASE-ISOLATED FTS5 SEARCH
-- Always execute exact identifier routing BEFORE calling this query.
-- Skip MATCH completely if zero tokens survive sanitization.
SELECT
  rn.node_id,
  rn.slug,
  rn.node_type,
  rn.code_label,
  rn.title,
  rn.citation,
  rn.status,
  rn.authority_score,
  bm25(release_search_index, 0, 0, 0, 0, 0, 10, 6, 8, 2) AS rank_score
FROM release_search_index AS f
JOIN release_nodes AS rn
  ON rn.release_id = ?1
 AND rn.node_id = f.node_id
WHERE f.release_id = ?1
  AND release_search_index MATCH ?2
ORDER BY rank_score ASC, rn.authority_score DESC, rn.node_id ASC
LIMIT ?3;

-- 2. BITEMPORAL POINT-IN-TIME VISIBILITY ("What LexGraph displayed at timestamp ?1")
-- Guaranteed 100% consistent with active_release after both activation and rollback.
WITH historical_release AS (
  SELECT release_id
  FROM release_activation_history
  WHERE activated_at <= ?1
  ORDER BY activated_at DESC, event_id DESC
  LIMIT 1
)
SELECT rn.*
FROM release_nodes AS rn
JOIN historical_release AS hr
  ON hr.release_id = rn.release_id
WHERE rn.node_id = ?2;

-- 3. PUBLIC REVIEW-STATE FILTERED GRAPH EDGES (Active Release)
-- Suppresses unverified judicial treatment labels (INTERPRETS, FOLLOWS, DISTINGUISHES,
-- OVERRULES, STRUCK_DOWN) from public views while allowing verified structural & CITES links.
SELECT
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
  AND (
    re.rel_type NOT IN ('INTERPRETS', 'FOLLOWS', 'DISTINGUISHES', 'OVERRULES', 'STRUCK_DOWN')
    OR re.review_state = 'VERIFIED'
  );
