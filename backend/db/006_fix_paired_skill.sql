-- Correct the AutoARIMA skill statistics.
--
-- The locked protocol requires that methods be compared on their common target
-- dates. Methods have different minimum training lengths, so they are not
-- scored at the same origins: the naive comparators, AutoETS and the boosted
-- trees need 60 usable observations and score up to 132 origins per series at
-- h = 1, while AutoARIMA needs 96 and scores 93 to 96.
--
-- The stored values for AutoARIMA were computed by dividing its mean absolute
-- error over its own origins by the comparator's over all of theirs. That is
-- not a paired comparison. Values for AutoETS and the boosted trees are
-- unaffected because their origin counts match the comparators', so pairing is
-- a no-op for them.
--
-- This migration recomputes every skill value from benchmark_origin on the
-- common target dates, and records the number of common dates behind each one
-- so that the pairing is visible rather than implied.

ALTER TABLE benchmark_score ADD COLUMN IF NOT EXISTS n_common_rw INTEGER;
ALTER TABLE benchmark_score ADD COLUMN IF NOT EXISTS n_common_sn INTEGER;

COMMENT ON COLUMN benchmark_score.n_common_rw IS
  'Target dates shared with the random walk; the denominator of skill_vs_random_walk.';
COMMENT ON COLUMN benchmark_score.n_common_sn IS
  'Target dates shared with the seasonal naive; the denominator of skill_vs_seasonal_naive.';

-- Recompute against the random walk.
WITH paired AS (
    SELECT c.protocol_id, c.series_id, c.model, c.horizon,
           count(*) AS n_common,
           avg(abs(c.error)) AS mae_candidate,
           avg(abs(b.error)) AS mae_base
    FROM benchmark_origin c
    JOIN benchmark_origin b
      ON  b.protocol_id   = c.protocol_id
      AND b.series_id     = c.series_id
      AND b.horizon       = c.horizon
      AND b.target_period = c.target_period
    WHERE b.model = 'RandomWalk' AND c.model <> 'RandomWalk'
    GROUP BY c.protocol_id, c.series_id, c.model, c.horizon
)
UPDATE benchmark_score s
SET skill_vs_random_walk = CASE WHEN p.mae_base > 0
                                THEN 1 - p.mae_candidate / p.mae_base END,
    n_common_rw = p.n_common
FROM paired p
WHERE s.protocol_id = p.protocol_id
  AND s.series_id   = p.series_id
  AND s.model       = p.model
  AND s.horizon     = p.horizon;

-- Recompute against the seasonal naive.
WITH paired AS (
    SELECT c.protocol_id, c.series_id, c.model, c.horizon,
           count(*) AS n_common,
           avg(abs(c.error)) AS mae_candidate,
           avg(abs(b.error)) AS mae_base
    FROM benchmark_origin c
    JOIN benchmark_origin b
      ON  b.protocol_id   = c.protocol_id
      AND b.series_id     = c.series_id
      AND b.horizon       = c.horizon
      AND b.target_period = c.target_period
    WHERE b.model = 'SeasonalNaive' AND c.model <> 'SeasonalNaive'
    GROUP BY c.protocol_id, c.series_id, c.model, c.horizon
)
UPDATE benchmark_score s
SET skill_vs_seasonal_naive = CASE WHEN p.mae_base > 0
                                   THEN 1 - p.mae_candidate / p.mae_base END,
    n_common_sn = p.n_common
FROM paired p
WHERE s.protocol_id = p.protocol_id
  AND s.series_id   = p.series_id
  AND s.model       = p.model
  AND s.horizon     = p.horizon;
