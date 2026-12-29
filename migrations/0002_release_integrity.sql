-- Additive guards. The original freeze triggers only inspect the old release
-- on UPDATE, so a staged row could otherwise be moved into a frozen release.
CREATE TRIGGER IF NOT EXISTS trg_nodes_no_release_move
BEFORE UPDATE OF release_id ON release_nodes WHEN NEW.release_id IS NOT OLD.release_id
BEGIN SELECT RAISE(ABORT, 'RELEASE_MEMBERSHIP_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS trg_edges_no_release_move
BEFORE UPDATE OF release_id ON release_edges WHEN NEW.release_id IS NOT OLD.release_id
BEGIN SELECT RAISE(ABORT, 'RELEASE_MEMBERSHIP_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS trg_manifests_no_release_move
BEFORE UPDATE OF release_id ON release_manifests WHEN NEW.release_id IS NOT OLD.release_id
BEGIN SELECT RAISE(ABORT, 'RELEASE_MEMBERSHIP_IMMUTABLE'); END;

CREATE TRIGGER IF NOT EXISTS trg_releases_start_staged
BEFORE INSERT ON releases WHEN NEW.status <> 'STAGED'
BEGIN SELECT RAISE(ABORT, 'RELEASE_MUST_START_STAGED'); END;

CREATE TRIGGER IF NOT EXISTS trg_active_release_no_delete
BEFORE DELETE ON active_release
BEGIN SELECT RAISE(ABORT, 'ACTIVATION_REQUIRES_POINTER_UPDATE'); END;

-- Verify release-local membership and content identity before freezing.
-- Staging may import members and edges in arbitrary order.
CREATE TRIGGER IF NOT EXISTS trg_release_check_members
BEFORE UPDATE OF status ON releases WHEN OLD.status='STAGED' AND NEW.status='VERIFIED'
BEGIN
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM release_nodes n
    LEFT JOIN legal_nodes l ON l.id=n.node_id
    LEFT JOIN legal_revisions v ON v.revision_id=n.revision_id AND v.node_id=n.node_id
    LEFT JOIN release_nodes parent ON parent.release_id=n.release_id AND parent.node_id=n.parent_id
    WHERE n.release_id=NEW.release_id AND (
      l.node_type IS NOT n.node_type OR v.r2_key IS NOT n.r2_key OR v.status IS NOT n.status
      OR length(v.source_hash)<>64 OR v.source_hash GLOB '*[^a-f0-9]*'
      OR substr(n.r2_key,-70) <> '/' || v.source_hash || '.json'
      OR (n.parent_id IS NOT NULL AND parent.node_id IS NULL)
    ) LIMIT 1
  ) THEN RAISE(ABORT, 'RELEASE_NODE_BINDING_INVALID') END;
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM release_edges e
    LEFT JOIN release_nodes s ON s.release_id=e.release_id AND s.node_id=e.source_id
    LEFT JOIN release_nodes t ON t.release_id=e.release_id AND t.node_id=e.target_id
    WHERE e.release_id=NEW.release_id AND (s.node_id IS NULL OR t.node_id IS NULL
       OR (e.source_revision_id IS NOT NULL AND e.source_revision_id IS NOT s.revision_id)
       OR (e.target_revision_id IS NOT NULL AND e.target_revision_id IS NOT t.revision_id))
    LIMIT 1
  ) THEN RAISE(ABORT, 'RELEASE_EDGE_BINDING_INVALID') END;
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM release_manifests m
    LEFT JOIN release_nodes n ON n.release_id=m.release_id AND n.node_id=m.instrument_id
    WHERE m.release_id=NEW.release_id AND (n.node_type IS NOT 'INSTRUMENT'
       OR length(m.manifest_hash)<>64 OR m.manifest_hash GLOB '*[^a-f0-9]*'
       OR m.r2_key <> 'acts/' || m.instrument_id || '/manifests/' || m.manifest_hash || '.json')
    LIMIT 1
  ) THEN RAISE(ABORT, 'RELEASE_MANIFEST_BINDING_INVALID') END;
END;
