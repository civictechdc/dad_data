-- Batches of ballots that Rhode Island audited. Batches counted together have a row each, without a
-- result, and a row for their sum, with the result. `is_sum` marks that row, so that its ballots
-- are not counted twice.
SELECT b.*, coalesce(p.batches > 1 AND p.ballots = b.ballots_in_batch, false) AS is_sum
FROM ri_rla_batches b
LEFT JOIN (
  SELECT "Year", combined_batch, count(*) AS batches, sum(ballots_in_batch) AS ballots
  FROM ri_rla_batches WHERE combined_batch IS NOT NULL
  GROUP BY "Year", combined_batch
) p ON p."Year" = b."Year" AND p.combined_batch = b.batch_name
