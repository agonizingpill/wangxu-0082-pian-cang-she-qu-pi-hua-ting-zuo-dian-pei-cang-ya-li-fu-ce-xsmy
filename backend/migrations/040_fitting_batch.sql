ALTER TABLE seat_fittings ADD COLUMN created_at timestamptz NOT NULL DEFAULT now();

-- At most one pending reconstruction per fitting, so retries and late calibration
-- batches never create duplicate queue entries or duplicate results.
CREATE UNIQUE INDEX jobs_one_pending_reconstruction
    ON jobs ((payload->>'code'))
    WHERE kind = 'reconstruct_seat_pressure' AND status = 'queued';
