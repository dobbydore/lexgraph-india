-- Activate the Phase 5A seed release locally (also works when a pilot release is already active).
INSERT INTO active_release (id, release_id, last_action, updated_by, change_reason, updated_at)
SELECT 1, 'REL_SEED_STATUTES_1', 'ACTIVATE', 'seed-loader', 'Activate Phase 5A statutory seed release', '2026-12-27T09:30:00Z'
WHERE NOT EXISTS (SELECT 1 FROM active_release WHERE id = 1);
UPDATE active_release
SET release_id = 'REL_SEED_STATUTES_1', last_action = 'ACTIVATE', updated_by = 'seed-loader',
    change_reason = 'Activate Phase 5A statutory seed release', updated_at = '2026-12-27T09:30:00Z'
WHERE id = 1 AND release_id != 'REL_SEED_STATUTES_1';
