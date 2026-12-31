/** Static SQL fragments shared by search, graph, reader and directory queries. */
export const TREATMENT_RELS = ["INTERPRETS", "FOLLOWS", "DISTINGUISHES", "OVERRULES", "STRUCK_DOWN"] as const;
const treatment = TREATMENT_RELS.map((name) => "'" + name + "'").join(", ");

export function visibleNode(alias: "rn" | "nb"): string {
  // This is an internal alias, never a request parameter. A release snapshot
  // cannot override a withdrawn source or publish a case with an unreviewed revision.
  return `EXISTS (
    SELECT 1 FROM legal_revisions AS vr
    JOIN source_evidence AS ve ON ve.evidence_id = vr.source_evidence_id
    JOIN legal_nodes AS vn ON vn.id = vr.node_id
    WHERE vr.revision_id = ${alias}.revision_id AND vr.node_id = ${alias}.node_id
      AND vr.r2_key = ${alias}.r2_key AND vn.node_type = ${alias}.node_type
      AND ve.review_state = 'VERIFIED'
      AND (vn.node_type <> 'CASE' OR
        (${alias}.editorial_review_state = 'VERIFIED' AND vr.editorial_review_state = 'VERIFIED'))
    LIMIT 1)`;
}

export const VISIBLE_EDGE = `(re.review_state = 'VERIFIED'
  AND (re.rel_type NOT IN (${treatment}) OR EXISTS (
    SELECT 1 FROM source_evidence AS proof
    WHERE proof.evidence_id = re.evidence_id AND proof.review_state = 'VERIFIED'
    AND length(trim(proof.page_or_para)) > 0 LIMIT 1))
  AND (re.source_revision_id IS NULL OR EXISTS (
    SELECT 1 FROM release_nodes AS es WHERE es.release_id = re.release_id
    AND es.node_id = re.source_id AND es.revision_id = re.source_revision_id LIMIT 1))
  AND (re.target_revision_id IS NULL OR EXISTS (
    SELECT 1 FROM release_nodes AS et WHERE et.release_id = re.release_id
    AND et.node_id = re.target_id AND et.revision_id = re.target_revision_id LIMIT 1)))`;
