-- LexGraph India (SPEC v1.0) — Enrichment Lease Lifecycle Queries
-- NOTE: Public enrichment endpoint remains DISABLED for the 8-node pilot and v1.

-- 1. SWEEP EXPIRED FINAL-ATTEMPT LEASES TO EXHAUSTED (prevents permanent PENDING hang)
UPDATE enrichment_jobs
SET status = 'EXHAUSTED',
    error_message = COALESCE(error_message, 'LEASE_EXPIRED_AT_MAX_ATTEMPTS'),
    updated_at = ?1
WHERE status = 'PENDING'
  AND lease_expires_at <= ?1
  AND attempt_count >= max_attempts;

-- 2. ACQUIRE OR RECLAIM LEASE (respects max_attempts and next_retry_at backoff)
-- Worker proceeds ONLY if result.meta.changes === 1.
INSERT INTO enrichment_jobs (
  job_key, revision_id, source_hash, prompt_version, model_version,
  status, owner_token, lease_expires_at, attempt_count, max_attempts, next_retry_at, updated_at
)
VALUES (?1, ?2, ?3, ?4, ?5, 'PENDING', ?6, ?7, 1, 3, NULL, ?8)
ON CONFLICT(job_key) DO UPDATE SET
  status = 'PENDING',
  owner_token = excluded.owner_token,
  lease_expires_at = excluded.lease_expires_at,
  attempt_count = enrichment_jobs.attempt_count + 1,
  next_retry_at = NULL,
  error_message = NULL,
  updated_at = excluded.updated_at
WHERE enrichment_jobs.attempt_count < enrichment_jobs.max_attempts
  AND (
    (enrichment_jobs.status = 'FAILED'
      AND (enrichment_jobs.next_retry_at IS NULL OR enrichment_jobs.next_retry_at <= excluded.updated_at))
    OR (enrichment_jobs.status = 'PENDING'
      AND enrichment_jobs.lease_expires_at <= excluded.updated_at)
  );

-- 3. GUARDED COMPLETION (blocks expired owner AND revisions rolled back out of active_release)
-- Publish candidate_r2_key pointer ONLY if result.meta.changes === 1.
UPDATE enrichment_jobs
SET status = 'COMPLETED',
    candidate_r2_key = ?1,
    prompt_tokens = ?2,
    output_tokens = ?3,
    completed_at = ?4,
    updated_at = ?4
WHERE job_key = ?5
  AND status = 'PENDING'
  AND owner_token = ?6
  AND lease_expires_at > ?4
  AND revision_id = ?7
  AND EXISTS (
    SELECT 1
    FROM active_release ar
    JOIN release_nodes rn
      ON rn.release_id = ar.release_id
     AND rn.revision_id = enrichment_jobs.revision_id
    WHERE ar.id = 1
  );

-- 4. GUARDED FAILURE WITH EXPONENTIAL BACKOFF
UPDATE enrichment_jobs
SET status = CASE
      WHEN attempt_count >= max_attempts THEN 'EXHAUSTED'
      ELSE 'FAILED'
    END,
    error_message = ?1,
    next_retry_at = CASE
      WHEN attempt_count >= max_attempts THEN NULL
      ELSE ?2
    END,
    updated_at = ?3
WHERE job_key = ?4
  AND status = 'PENDING'
  AND owner_token = ?5
  AND lease_expires_at > ?3
  AND revision_id = ?6;
