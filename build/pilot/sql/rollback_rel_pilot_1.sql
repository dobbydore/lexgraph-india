UPDATE active_release
SET release_id = 'REL_PILOT_1', last_action = 'ROLLBACK', updated_by = 'pilot-loader',
    change_reason = 'Rollback to baseline release', updated_at = '2026-12-27T08:00:00Z'
WHERE id = 1;
