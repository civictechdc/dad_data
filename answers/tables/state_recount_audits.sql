-- Post-election audits that states publish, one row per state and year.
WITH checks AS (
  SELECT "Year", 'CO' AS state, 'co_rla' AS source, contest_name, 0 AS batch, CAST(NULL AS DOUBLE) AS variance FROM co_rla_contests
  UNION ALL SELECT "Year", 'CO', 'co_rla', NULL, 1, variance FROM co_rla_batches
  UNION ALL SELECT "Year", 'RI', 'ri_rla', contest_name, CASE WHEN is_sum THEN 0 ELSE 1 END, variance FROM rhode_island_audits
  -- Georgia has a row for each contest in a county.
  UNION ALL SELECT "Year", 'GA', 'ga_rla', upper(contest),
    CASE WHEN row_number() OVER (PARTITION BY "Year", election, county_fips_2022 ORDER BY contest) = 1 THEN 1 ELSE 0 END, votes_apart
  FROM ga_rla_audits
  -- North Carolina has a row for each candidate in a sample.
  UNION ALL SELECT "Year", 'NC', 'nc_sample_audit', contest,
    CASE WHEN row_number() OVER (PARTITION BY "Year", county_fips_2022, sample ORDER BY contest) = 1 THEN 1 ELSE 0 END, difference
  FROM nc_hand_counts_2024
  -- New Mexico has a row for each contest in a precinct.
  UNION ALL SELECT "Year", 'NM', 'nm_audit_pdf', upper(contest),
    CASE WHEN row_number() OVER (PARTITION BY "Year", election, county_name, precinct ORDER BY contest) = 1 THEN 1 ELSE 0 END, votes_apart
  FROM nm_vr_audits
)
SELECT "Year", state AS "State_Abbr", source, count(DISTINCT contest_name) AS contests,
       sum(batch) AS batches, coalesce(sum(abs(variance)), 0.0) AS variance,
       sum(abs(variance)) FILTER (WHERE source = 'co_rla') AS manifest_abs_variance,
       sum(abs(variance)) FILTER (WHERE source IN ('ga_rla', 'nc_sample_audit', 'nm_audit_pdf')) AS tally_abs_variance,
       sum(abs(variance)) FILTER (WHERE source = 'ri_rla') AS margin_abs_variance
FROM checks
GROUP BY "Year", state, source
