-- Batches of ballots that Rhode Island audited. Batches counted together have a row each, without a
-- result, and a row for their sum, with the result. `is_sum` marks that row, so that its ballots
-- are not counted twice.
SELECT b.*, coalesce(b.combined_batch IS NOT NULL AND s.batches > 1 AND 2 * b.ballots_in_batch = s.ballots, false) AS is_sum
FROM ri_rla_batches b
LEFT JOIN (
  SELECT "Year", combined_batch, count(*) AS batches, sum(ballots_in_batch) AS ballots
  FROM ri_rla_batches WHERE combined_batch IS NOT NULL
  GROUP BY "Year", combined_batch
) s ON s."Year" = b."Year" AND s.combined_batch = b.combined_batch
