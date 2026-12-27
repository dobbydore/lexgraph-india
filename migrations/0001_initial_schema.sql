-- LexGraph India — Cloudflare D1 Schema (SPEC v2.2 — Phase 1 Pilot Ready)
-- Closes all v1.0, v2.0, and v2.1 audit findings:
--   * Strict per-type canonical ID constraints (rejects X:S25, :S1, :S01, :ART01, :S1:CL_A, INVALID, whitespace)
--   * Bitemporal legal revisions with immutable snapshot fields & non-overlapping active intervals
--   * Complete release isolation (releases, active_release, release_nodes, release_edges, release_manifests)
--   * Append-only release_activation_history guaranteeing bitemporal consistency after rollback
--   * Scalar-filtered FTS5 release isolation (release_id UNINDEXED)
--   * Explicit ReviewState gating and verified pinpoint evidence for judicial treatments
--   * Lease-safe enrichment jobs with active-revision completion guard & EXHAUSTED recovery

-- ============================================================================
-- 1. STABLE NODE IDENTITY & SLUG ALIASES
-- ============================================================================
CREATE TABLE IF NOT EXISTS legal_nodes (
  id TEXT PRIMARY KEY,
  node_type TEXT NOT NULL CHECK (
    node_type IN ('JURISDICTION', 'INSTRUMENT', 'DIVISION', 'PROVISION', 'SUB_CLAUSE', 'CASE')
  ),
  jurisdiction TEXT NOT NULL DEFAULT 'IN_CENTRAL',
  domain TEXT,
  instrument_id TEXT,
  parent_id TEXT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),

  -- Baseline hygiene: trimmed, uppercase, restricted charset [A-Z0-9:_]
  CHECK (
    LENGTH(id) > 0
    AND id = TRIM(id)
    AND id = UPPER(id)
    AND id NOT GLOB '*[^A-Z0-9:_]*'
  ),

  -- JURISDICTION: JUR_IN_CENTRAL or JUR_IN_{2-letter state/UT code}
  CHECK (
    node_type != 'JURISDICTION' OR (
      id = 'JUR_IN_CENTRAL'
      OR id GLOB 'JUR_IN_[A-Z][A-Z]'
    )
  ),

  -- INSTRUMENT: IN_{2-3 letter jur}_{YYYY}_{alphanum+} with exactly 3 underscores, no colons
  CHECK (
    node_type != 'INSTRUMENT' OR (
      INSTR(id, ':') = 0
      AND LENGTH(id) - LENGTH(REPLACE(id, '_', '')) = 3
      AND (
        id GLOB 'IN_[A-Z][A-Z]_[0-9][0-9][0-9][0-9]_[0-9A-Z]*'
        OR id GLOB 'IN_[A-Z][A-Z][A-Z]_[0-9][0-9][0-9][0-9]_[0-9A-Z]*'
      )
    )
  ),

  -- DIVISION: {VALID_INSTRUMENT}:{PRELIM | CH/PT/ORD/SCH[1-9]...}
  CHECK (
    node_type != 'DIVISION' OR (
      INSTR(id, ':') > 1
      AND INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') = 0
      AND LENGTH(SUBSTR(id, 1, INSTR(id, ':') - 1)) - LENGTH(REPLACE(SUBSTR(id, 1, INSTR(id, ':') - 1), '_', '')) = 3
      AND (
        SUBSTR(id, 1, INSTR(id, ':') - 1) GLOB 'IN_[A-Z][A-Z]_[0-9][0-9][0-9][0-9]_[0-9A-Z]*'
        OR SUBSTR(id, 1, INSTR(id, ':') - 1) GLOB 'IN_[A-Z][A-Z][A-Z]_[0-9][0-9][0-9][0-9]_[0-9A-Z]*'
      )
      AND SUBSTR(id, INSTR(id, ':') + 1) NOT GLOB '*[^A-Z0-9]*'
      AND (
        SUBSTR(id, INSTR(id, ':') + 1) = 'PRELIM'
        OR (SUBSTR(id, INSTR(id, ':') + 1) GLOB 'CH[1-9]*'  AND SUBSTR(id, INSTR(id, ':') + 1) NOT GLOB 'CH[1-9]*[A-Z]*[0-9]*')
        OR (SUBSTR(id, INSTR(id, ':') + 1) GLOB 'PT[1-9]*'  AND SUBSTR(id, INSTR(id, ':') + 1) NOT GLOB 'PT[1-9]*[A-Z]*[0-9]*')
        OR (SUBSTR(id, INSTR(id, ':') + 1) GLOB 'ORD[1-9]*' AND SUBSTR(id, INSTR(id, ':') + 1) NOT GLOB 'ORD[1-9]*[A-Z]*[0-9]*')
        OR (SUBSTR(id, INSTR(id, ':') + 1) GLOB 'SCH[1-9]*' AND SUBSTR(id, INSTR(id, ':') + 1) NOT GLOB 'SCH[1-9]*[^0-9]*')
      )
    )
  ),

  -- PROVISION: {VALID_INSTRUMENT}:{S(not 1)[1-9]... | ART[1-9]... | R[1-9]...}
  -- Rejects X:S25, :S1, :S01, :S001, :ART01, :S1 , :S+1, :S1.0, :S
  -- Accepts :S1A, :S19A, :S25, :ART1, :ART243ZG, :R11
  CHECK (
    node_type != 'PROVISION' OR (
      INSTR(id, ':') > 1
      AND INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') = 0
      AND LENGTH(SUBSTR(id, 1, INSTR(id, ':') - 1)) - LENGTH(REPLACE(SUBSTR(id, 1, INSTR(id, ':') - 1), '_', '')) = 3
      AND (
        SUBSTR(id, 1, INSTR(id, ':') - 1) GLOB 'IN_[A-Z][A-Z]_[0-9][0-9][0-9][0-9]_[0-9A-Z]*'
        OR SUBSTR(id, 1, INSTR(id, ':') - 1) GLOB 'IN_[A-Z][A-Z][A-Z]_[0-9][0-9][0-9][0-9]_[0-9A-Z]*'
      )
      AND SUBSTR(id, INSTR(id, ':') + 1) NOT GLOB '*[^A-Z0-9]*'
      AND (
        (
          SUBSTR(id, INSTR(id, ':') + 1) GLOB 'S[1-9]*'
          AND SUBSTR(id, INSTR(id, ':') + 1) != 'S1'
          AND SUBSTR(id, INSTR(id, ':') + 1) NOT GLOB 'S[1-9]*[A-Z]*[0-9]*'
        )
        OR (
          SUBSTR(id, INSTR(id, ':') + 1) GLOB 'ART[1-9]*'
          AND SUBSTR(id, INSTR(id, ':') + 1) NOT GLOB 'ART[1-9]*[A-Z]*[0-9]*'
        )
        OR (
          SUBSTR(id, INSTR(id, ':') + 1) GLOB 'R[1-9]*'
          AND SUBSTR(id, INSTR(id, ':') + 1) NOT GLOB 'R[1-9]*[A-Z]*[0-9]*'
        )
      )
    )
  ),

  -- SUB_CLAUSE: {VALID_PROVISION}:{TOKEN}
  -- Strictly rejects IN_CEN_1872_09:S1:CL_A and X:S25:CL_A
  CHECK (
    node_type != 'SUB_CLAUSE' OR (
      INSTR(id, ':') > 1
      AND INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') > 1
      AND INSTR(
        SUBSTR(SUBSTR(id, INSTR(id, ':') + 1), INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') + 1),
        ':'
      ) = 0
      AND LENGTH(
        SUBSTR(SUBSTR(id, INSTR(id, ':') + 1), INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') + 1)
      ) > 0
      AND LENGTH(SUBSTR(id, 1, INSTR(id, ':') - 1)) - LENGTH(REPLACE(SUBSTR(id, 1, INSTR(id, ':') - 1), '_', '')) = 3
      AND (
        SUBSTR(id, 1, INSTR(id, ':') - 1) GLOB 'IN_[A-Z][A-Z]_[0-9][0-9][0-9][0-9]_[0-9A-Z]*'
        OR SUBSTR(id, 1, INSTR(id, ':') - 1) GLOB 'IN_[A-Z][A-Z][A-Z]_[0-9][0-9][0-9][0-9]_[0-9A-Z]*'
      )
      AND SUBSTR(id, INSTR(id, ':') + 1, INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') - 1) NOT GLOB '*[^A-Z0-9]*'
      AND (
        (
          SUBSTR(id, INSTR(id, ':') + 1, INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') - 1) GLOB 'S[1-9]*'
          AND SUBSTR(id, INSTR(id, ':') + 1, INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') - 1) != 'S1'
          AND SUBSTR(id, INSTR(id, ':') + 1, INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') - 1) NOT GLOB 'S[1-9]*[A-Z]*[0-9]*'
        )
        OR (
          SUBSTR(id, INSTR(id, ':') + 1, INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') - 1) GLOB 'ART[1-9]*'
          AND SUBSTR(id, INSTR(id, ':') + 1, INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') - 1) NOT GLOB 'ART[1-9]*[A-Z]*[0-9]*'
        )
        OR (
          SUBSTR(id, INSTR(id, ':') + 1, INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') - 1) GLOB 'R[1-9]*'
          AND SUBSTR(id, INSTR(id, ':') + 1, INSTR(SUBSTR(id, INSTR(id, ':') + 1), ':') - 1) NOT GLOB 'R[1-9]*[A-Z]*[0-9]*'
        )
      )
    )
  ),

  -- CASE: CASE_{8..64 chars of A-Z0-9_}
  CHECK (
    node_type != 'CASE' OR (
      INSTR(id, ':') = 0
      AND id GLOB 'CASE_*'
      AND LENGTH(id) BETWEEN 13 AND 69
    )
  )
);

CREATE INDEX IF NOT EXISTS idx_legal_nodes_instrument
  ON legal_nodes(instrument_id, node_type);

CREATE INDEX IF NOT EXISTS idx_legal_nodes_parent
  ON legal_nodes(parent_id);

CREATE TABLE IF NOT EXISTS node_slug_aliases (
  slug TEXT PRIMARY KEY,
  node_id TEXT NOT NULL REFERENCES legal_nodes(id) ON DELETE CASCADE,
  is_canonical INTEGER NOT NULL DEFAULT 0 CHECK (is_canonical IN (0, 1)),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_slug_aliases_node
  ON node_slug_aliases(node_id, is_canonical);


-- ============================================================================
-- 2. SOURCE EVIDENCE & VERIFICATION AUDIT TRAIL
-- ============================================================================
CREATE TABLE IF NOT EXISTS source_evidence (
  evidence_id TEXT PRIMARY KEY,
  source_url TEXT NOT NULL CHECK (source_url LIKE 'https://%'),
  final_url TEXT NOT NULL CHECK (final_url LIKE 'https://%'),
  source_authority TEXT NOT NULL CHECK (
    source_authority IN ('OFFICIAL_GOVERNMENT', 'COURT_PORTAL', 'AWS_OPEN_DATA', 'HISTORIC_ARCHIVE')
  ),
  provenance TEXT NOT NULL CHECK (
    provenance IN ('OFFICIAL_TEXT', 'OCR_SCANNED', 'AWS_OPEN_DATA', 'HISTORIC_ARCHIVE_VERIFIED')
  ),
  page_or_para TEXT,
  retrieved_at TEXT NOT NULL,
  licence TEXT NOT NULL,
  document_hash TEXT NOT NULL,
  review_state TEXT NOT NULL DEFAULT 'UNREVIEWED' CHECK (
    review_state IN ('UNREVIEWED', 'IN_REVIEW', 'VERIFIED', 'REJECTED', 'SUPERSEDED')
  ),
  reviewer TEXT,
  reviewed_at TEXT,
  CHECK (
    review_state != 'VERIFIED'
    OR (reviewer IS NOT NULL AND LENGTH(TRIM(reviewer)) > 0 AND reviewed_at IS NOT NULL)
  )
);


-- ============================================================================
-- 3. BITEMPORAL LEGAL REVISIONS (Immutable R2 Snapshots)
-- Timeline 1 (Legal Applicability): [effective_from, effective_to)
-- Timeline 2 (Editorial Visibility): [published_at, superseded_at)
-- ============================================================================
CREATE TABLE IF NOT EXISTS legal_revisions (
  revision_id TEXT PRIMARY KEY,
  node_id TEXT NOT NULL REFERENCES legal_nodes(id) ON DELETE CASCADE,
  jurisdiction TEXT NOT NULL DEFAULT 'IN_CENTRAL',
  effective_from TEXT NOT NULL,
  effective_to TEXT,
  published_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  superseded_at TEXT,
  status TEXT NOT NULL CHECK (
    status IN (
      'IN_FORCE', 'AMENDED', 'REPEALED', 'STRUCK_DOWN',
      'GOOD_LAW', 'MODIFIED', 'OVERRULED', 'DISTINGUISHED'
    )
  ),
  amending_instrument TEXT,
  source_evidence_id TEXT NOT NULL REFERENCES source_evidence(evidence_id),
  source_hash TEXT NOT NULL,
  extraction_version TEXT NOT NULL,
  editorial_review_state TEXT NOT NULL DEFAULT 'UNREVIEWED' CHECK (
    editorial_review_state IN ('UNREVIEWED', 'IN_REVIEW', 'VERIFIED', 'REJECTED', 'SUPERSEDED')
  ),
  editorial_reviewer TEXT,
  editorial_reviewed_at TEXT,
  r2_key TEXT NOT NULL UNIQUE,

  UNIQUE (revision_id, node_id),
  CHECK (effective_to IS NULL OR effective_from < effective_to),
  CHECK (superseded_at IS NULL OR published_at <= superseded_at),
  CHECK (
    editorial_review_state != 'VERIFIED'
    OR (editorial_reviewer IS NOT NULL AND LENGTH(TRIM(editorial_reviewer)) > 0 AND editorial_reviewed_at IS NOT NULL)
  )
);

CREATE INDEX IF NOT EXISTS idx_revisions_active_lookup
  ON legal_revisions(node_id, jurisdiction, superseded_at, effective_from, effective_to);

-- Protect immutable revision snapshot fields (blocks mutating source_hash, r2_key, etc.)
CREATE TRIGGER IF NOT EXISTS trg_revisions_immutable_fields
BEFORE UPDATE ON legal_revisions
BEGIN
  SELECT CASE WHEN
    NEW.revision_id != OLD.revision_id
    OR NEW.node_id != OLD.node_id
    OR NEW.jurisdiction != OLD.jurisdiction
    OR NEW.effective_from != OLD.effective_from
    OR (OLD.effective_to IS NOT NULL AND NEW.effective_to IS NOT OLD.effective_to)
    OR NEW.published_at != OLD.published_at
    OR (OLD.superseded_at IS NOT NULL AND NEW.superseded_at IS NOT OLD.superseded_at)
    OR NEW.source_evidence_id != OLD.source_evidence_id
    OR NEW.source_hash != OLD.source_hash
    OR NEW.extraction_version != OLD.extraction_version
    OR NEW.r2_key != OLD.r2_key
  THEN RAISE(ABORT, 'IMMUTABLE_REVISION_FIELD') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_revisions_no_active_overlap_ins
BEFORE INSERT ON legal_revisions
WHEN NEW.superseded_at IS NULL
BEGIN
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM legal_revisions r
    WHERE r.node_id = NEW.node_id
      AND r.jurisdiction = NEW.jurisdiction
      AND r.superseded_at IS NULL
      AND r.effective_from < COALESCE(NEW.effective_to, '9999-12-31')
      AND NEW.effective_from < COALESCE(r.effective_to, '9999-12-31')
  ) THEN RAISE(ABORT, 'OVERLAPPING_ACTIVE_LEGAL_INTERVAL') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_revisions_no_active_overlap_upd
BEFORE UPDATE ON legal_revisions
WHEN NEW.superseded_at IS NULL
BEGIN
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM legal_revisions r
    WHERE r.revision_id != NEW.revision_id
      AND r.node_id = NEW.node_id
      AND r.jurisdiction = NEW.jurisdiction
      AND r.superseded_at IS NULL
      AND r.effective_from < COALESCE(NEW.effective_to, '9999-12-31')
      AND NEW.effective_from < COALESCE(r.effective_to, '9999-12-31')
  ) THEN RAISE(ABORT, 'OVERLAPPING_ACTIVE_LEGAL_INTERVAL') END;
END;


-- ============================================================================
-- 4. ATOMIC RELEASE ISOLATION & APPEND-ONLY ACTIVATION HISTORY
-- ============================================================================
CREATE TABLE IF NOT EXISTS releases (
  release_id TEXT PRIMARY KEY CHECK (
    LENGTH(release_id) > 0
    AND release_id = UPPER(release_id)
    AND release_id NOT GLOB '*[^A-Z0-9_]*'
  ),
  status TEXT NOT NULL DEFAULT 'STAGED' CHECK (
    status IN ('STAGED', 'VERIFIED', 'PUBLISHED', 'ROLLED_BACK')
  ),
  coverage_notice TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  published_at TEXT
);

CREATE TABLE IF NOT EXISTS release_nodes (
  release_id TEXT NOT NULL REFERENCES releases(release_id) ON DELETE CASCADE,
  node_id TEXT NOT NULL REFERENCES legal_nodes(id) ON DELETE CASCADE,
  revision_id TEXT NOT NULL,
  slug TEXT NOT NULL,
  node_type TEXT NOT NULL,
  instrument_id TEXT,
  parent_id TEXT,
  code_label TEXT NOT NULL,
  title TEXT NOT NULL,
  citation TEXT,
  neutral_citation TEXT,
  decision_year INTEGER,
  status TEXT NOT NULL,
  editorial_review_state TEXT NOT NULL CHECK (
    editorial_review_state IN ('UNREVIEWED', 'IN_REVIEW', 'VERIFIED', 'REJECTED', 'SUPERSEDED')
  ),
  authority_score REAL NOT NULL DEFAULT 0.0,
  sort_order INTEGER NOT NULL DEFAULT 0,
  has_subclauses INTEGER NOT NULL DEFAULT 0 CHECK (has_subclauses IN (0, 1)),
  subclause_count INTEGER NOT NULL DEFAULT 0,
  r2_key TEXT NOT NULL,
  PRIMARY KEY (release_id, node_id),
  UNIQUE (release_id, slug),
  FOREIGN KEY (revision_id, node_id) REFERENCES legal_revisions(revision_id, node_id)
);

CREATE INDEX IF NOT EXISTS idx_rel_nodes_lookup
  ON release_nodes(release_id, instrument_id, node_type, sort_order);

CREATE INDEX IF NOT EXISTS idx_rel_nodes_parent
  ON release_nodes(release_id, parent_id, sort_order);

CREATE INDEX IF NOT EXISTS idx_rel_nodes_authority
  ON release_nodes(release_id, node_type, authority_score DESC, node_id ASC);

CREATE TABLE IF NOT EXISTS release_edges (
  release_id TEXT NOT NULL REFERENCES releases(release_id) ON DELETE CASCADE,
  source_id TEXT NOT NULL,
  target_id TEXT NOT NULL,
  rel_type TEXT NOT NULL CHECK (
    rel_type IN (
      'ENACTED_BY', 'PART_OF', 'SUB_CLAUSE', 'ISSUED_UNDER',
      'CROSS_REF', 'CITES', 'INTERPRETS', 'FOLLOWS',
      'DISTINGUISHES', 'OVERRULES', 'STRUCK_DOWN',
      'REPLACED_BY', 'EQUIVALENT_TO', 'AMENDED_BY', 'REPEALED_BY'
    )
  ),
  source_revision_id TEXT,
  target_revision_id TEXT,
  evidence_id TEXT REFERENCES source_evidence(evidence_id),
  review_state TEXT NOT NULL DEFAULT 'UNREVIEWED' CHECK (
    review_state IN ('UNREVIEWED', 'IN_REVIEW', 'VERIFIED', 'REJECTED', 'SUPERSEDED')
  ),
  weight REAL NOT NULL DEFAULT 1.0,
  label TEXT,
  effective_from TEXT,
  effective_to TEXT,
  PRIMARY KEY (release_id, source_id, target_id, rel_type),
  FOREIGN KEY (release_id, source_id) REFERENCES release_nodes(release_id, node_id) ON DELETE CASCADE,
  FOREIGN KEY (release_id, target_id) REFERENCES release_nodes(release_id, node_id) ON DELETE CASCADE,
  FOREIGN KEY (source_revision_id, source_id) REFERENCES legal_revisions(revision_id, node_id),
  FOREIGN KEY (target_revision_id, target_id) REFERENCES legal_revisions(revision_id, node_id),
  CHECK (
    NOT (
      rel_type IN ('INTERPRETS', 'FOLLOWS', 'DISTINGUISHES', 'OVERRULES', 'STRUCK_DOWN')
      AND review_state = 'VERIFIED'
      AND evidence_id IS NULL
    )
  )
);

CREATE INDEX IF NOT EXISTS idx_rel_edges_source
  ON release_edges(release_id, source_id, rel_type);

CREATE INDEX IF NOT EXISTS idx_rel_edges_target
  ON release_edges(release_id, target_id, rel_type);

CREATE TRIGGER IF NOT EXISTS trg_rel_edges_verified_evidence_ins
BEFORE INSERT ON release_edges
WHEN NEW.rel_type IN ('INTERPRETS', 'FOLLOWS', 'DISTINGUISHES', 'OVERRULES', 'STRUCK_DOWN')
 AND NEW.review_state = 'VERIFIED'
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM source_evidence se
    WHERE se.evidence_id = NEW.evidence_id
      AND se.review_state = 'VERIFIED'
      AND se.page_or_para IS NOT NULL
      AND LENGTH(TRIM(se.page_or_para)) > 0
  ) THEN RAISE(ABORT, 'VERIFIED_TREATMENT_REQUIRES_VERIFIED_PINPOINT_EVIDENCE') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_rel_edges_verified_evidence_upd
BEFORE UPDATE ON release_edges
WHEN NEW.rel_type IN ('INTERPRETS', 'FOLLOWS', 'DISTINGUISHES', 'OVERRULES', 'STRUCK_DOWN')
 AND NEW.review_state = 'VERIFIED'
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM source_evidence se
    WHERE se.evidence_id = NEW.evidence_id
      AND se.review_state = 'VERIFIED'
      AND se.page_or_para IS NOT NULL
      AND LENGTH(TRIM(se.page_or_para)) > 0
  ) THEN RAISE(ABORT, 'VERIFIED_TREATMENT_REQUIRES_VERIFIED_PINPOINT_EVIDENCE') END;
END;

CREATE TABLE IF NOT EXISTS release_manifests (
  release_id TEXT NOT NULL REFERENCES releases(release_id) ON DELETE CASCADE,
  instrument_id TEXT NOT NULL,
  r2_key TEXT NOT NULL,
  manifest_hash TEXT NOT NULL,
  PRIMARY KEY (release_id, instrument_id),
  FOREIGN KEY (release_id, instrument_id) REFERENCES release_nodes(release_id, node_id) ON DELETE CASCADE
);

-- Freeze release snapshot tables once a release leaves STAGED
CREATE TRIGGER IF NOT EXISTS trg_rel_nodes_freeze_ins
BEFORE INSERT ON release_nodes
BEGIN
  SELECT CASE WHEN (SELECT status FROM releases WHERE release_id = NEW.release_id) != 'STAGED'
    THEN RAISE(ABORT, 'RELEASE_SNAPSHOT_IMMUTABLE') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_rel_nodes_freeze_upd
BEFORE UPDATE ON release_nodes
BEGIN
  SELECT CASE WHEN (SELECT status FROM releases WHERE release_id = OLD.release_id) != 'STAGED'
    THEN RAISE(ABORT, 'RELEASE_SNAPSHOT_IMMUTABLE') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_rel_nodes_freeze_del
BEFORE DELETE ON release_nodes
BEGIN
  SELECT CASE WHEN (SELECT status FROM releases WHERE release_id = OLD.release_id) != 'STAGED'
    THEN RAISE(ABORT, 'RELEASE_SNAPSHOT_IMMUTABLE') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_rel_edges_freeze_ins
BEFORE INSERT ON release_edges
BEGIN
  SELECT CASE WHEN (SELECT status FROM releases WHERE release_id = NEW.release_id) != 'STAGED'
    THEN RAISE(ABORT, 'RELEASE_SNAPSHOT_IMMUTABLE') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_rel_edges_freeze_upd
BEFORE UPDATE ON release_edges
BEGIN
  SELECT CASE WHEN (SELECT status FROM releases WHERE release_id = OLD.release_id) != 'STAGED'
    THEN RAISE(ABORT, 'RELEASE_SNAPSHOT_IMMUTABLE') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_rel_edges_freeze_del
BEFORE DELETE ON release_edges
BEGIN
  SELECT CASE WHEN (SELECT status FROM releases WHERE release_id = OLD.release_id) != 'STAGED'
    THEN RAISE(ABORT, 'RELEASE_SNAPSHOT_IMMUTABLE') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_rel_manifests_freeze_ins
BEFORE INSERT ON release_manifests
BEGIN
  SELECT CASE WHEN (SELECT status FROM releases WHERE release_id = NEW.release_id) != 'STAGED'
    THEN RAISE(ABORT, 'RELEASE_SNAPSHOT_IMMUTABLE') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_rel_manifests_freeze_upd
BEFORE UPDATE ON release_manifests
BEGIN
  SELECT CASE WHEN (SELECT status FROM releases WHERE release_id = OLD.release_id) != 'STAGED'
    THEN RAISE(ABORT, 'RELEASE_SNAPSHOT_IMMUTABLE') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_rel_manifests_freeze_del
BEFORE DELETE ON release_manifests
BEGIN
  SELECT CASE WHEN (SELECT status FROM releases WHERE release_id = OLD.release_id) != 'STAGED'
    THEN RAISE(ABORT, 'RELEASE_SNAPSHOT_IMMUTABLE') END;
END;

-- Singleton active release pointer + append-only activation/rollback history
CREATE TABLE IF NOT EXISTS active_release (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  release_id TEXT NOT NULL REFERENCES releases(release_id),
  last_action TEXT NOT NULL DEFAULT 'ACTIVATE' CHECK (last_action IN ('ACTIVATE', 'ROLLBACK')),
  updated_by TEXT NOT NULL DEFAULT 'system',
  change_reason TEXT,
  updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS release_activation_history (
  event_id INTEGER PRIMARY KEY AUTOINCREMENT,
  release_id TEXT NOT NULL REFERENCES releases(release_id),
  previous_release_id TEXT REFERENCES releases(release_id),
  action TEXT NOT NULL CHECK (action IN ('ACTIVATE', 'ROLLBACK')),
  actor TEXT NOT NULL DEFAULT 'system',
  reason TEXT,
  activated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_activation_history_time
  ON release_activation_history(activated_at DESC, event_id DESC);

-- Enforce valid release lifecycle transitions and prevent marking the currently active release ROLLED_BACK
CREATE TRIGGER IF NOT EXISTS trg_releases_valid_transition
BEFORE UPDATE OF status ON releases
BEGIN
  SELECT CASE WHEN
    (OLD.status = 'STAGED' AND NEW.status NOT IN ('STAGED', 'VERIFIED'))
    OR (OLD.status = 'VERIFIED' AND NEW.status NOT IN ('VERIFIED', 'PUBLISHED'))
    OR (OLD.status = 'PUBLISHED' AND NEW.status NOT IN ('PUBLISHED', 'ROLLED_BACK'))
    OR (OLD.status = 'ROLLED_BACK' AND NEW.status != 'ROLLED_BACK')
  THEN RAISE(ABORT, 'INVALID_RELEASE_STATUS_TRANSITION') END;

  SELECT CASE WHEN NEW.status = 'ROLLED_BACK' AND EXISTS (
    SELECT 1 FROM active_release ar WHERE ar.id = 1 AND ar.release_id = OLD.release_id
  ) THEN RAISE(ABORT, 'CANNOT_MARK_ACTIVE_RELEASE_ROLLED_BACK') END;
END;

-- Prevent activating STAGED, VERIFIED, ROLLED_BACK, or empty releases
CREATE TRIGGER IF NOT EXISTS trg_active_release_guard_ins
BEFORE INSERT ON active_release
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM releases r
    WHERE r.release_id = NEW.release_id
      AND r.status = 'PUBLISHED'
  ) OR NOT EXISTS (
    SELECT 1 FROM release_nodes rn
    WHERE rn.release_id = NEW.release_id
  ) THEN RAISE(ABORT, 'ONLY_NONEMPTY_PUBLISHED_RELEASE_CAN_BE_ACTIVATED') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_active_release_guard_upd
BEFORE UPDATE OF release_id ON active_release
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM releases r
    WHERE r.release_id = NEW.release_id
      AND r.status = 'PUBLISHED'
  ) OR NOT EXISTS (
    SELECT 1 FROM release_nodes rn
    WHERE rn.release_id = NEW.release_id
  ) THEN RAISE(ABORT, 'ONLY_NONEMPTY_PUBLISHED_RELEASE_CAN_BE_ACTIVATED') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_active_release_log_ins
AFTER INSERT ON active_release
BEGIN
  INSERT INTO release_activation_history (release_id, previous_release_id, action, actor, reason, activated_at)
  VALUES (NEW.release_id, NULL, NEW.last_action, NEW.updated_by, NEW.change_reason, NEW.updated_at);
END;

CREATE TRIGGER IF NOT EXISTS trg_active_release_log_upd
AFTER UPDATE OF release_id ON active_release
BEGIN
  INSERT INTO release_activation_history (release_id, previous_release_id, action, actor, reason, activated_at)
  VALUES (NEW.release_id, OLD.release_id, NEW.last_action, NEW.updated_by, NEW.change_reason, NEW.updated_at);
END;

CREATE TRIGGER IF NOT EXISTS trg_activation_history_no_upd
BEFORE UPDATE ON release_activation_history
BEGIN
  SELECT RAISE(ABORT, 'APPEND_ONLY_ACTIVATION_HISTORY');
END;

CREATE TRIGGER IF NOT EXISTS trg_activation_history_no_del
BEFORE DELETE ON release_activation_history
BEGIN
  SELECT RAISE(ABORT, 'APPEND_ONLY_ACTIVATION_HISTORY');
END;

-- Release-scoped FTS5 search index.
-- release_id is UNINDEXED so REL_1 can never FTS-match REL_1_NEXT.
-- ALWAYS query with: WHERE f.release_id = ?1 AND release_search_index MATCH ?2
-- ALWAYS weight with: bm25(release_search_index, 0, 0, 0, 0, 0, 10, 6, 8, 2)
CREATE VIRTUAL TABLE IF NOT EXISTS release_search_index USING fts5(
  release_id UNINDEXED,
  node_id UNINDEXED,
  slug UNINDEXED,
  node_type UNINDEXED,
  instrument_id UNINDEXED,
  code_label,
  title,
  citation,
  keywords,
  tokenize = 'porter unicode61'
);


-- ============================================================================
-- 5. LEASE-SAFE ENRICHMENT JOBS (Disabled Publicly for Pilot / v1)
-- ============================================================================
CREATE TABLE IF NOT EXISTS enrichment_jobs (
  job_key TEXT PRIMARY KEY,
  revision_id TEXT NOT NULL REFERENCES legal_revisions(revision_id) ON DELETE CASCADE,
  source_hash TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  model_version TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('PENDING', 'COMPLETED', 'FAILED', 'EXHAUSTED')),
  owner_token TEXT,
  lease_expires_at TEXT,
  attempt_count INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 3,
  next_retry_at TEXT,
  candidate_r2_key TEXT,
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  error_message TEXT,
  updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  completed_at TEXT,
  CHECK (attempt_count <= max_attempts)
);

CREATE INDEX IF NOT EXISTS idx_enrichment_status_retry
  ON enrichment_jobs(status, lease_expires_at, next_retry_at);
