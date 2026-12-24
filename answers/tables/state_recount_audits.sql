-- Post-election audits that states publish, one row per state and year.
WITH checks AS (
  SELECT "Year", 'CO' AS state, 'co_rla' AS source, contest_name, 0 AS batch, CAST(NULL AS DOUBLE) AS variance FROM co_rla_contests
  UNION ALL SELECT "Year", 'CO', 'co_rla', NULL, 1, variance FROM co_rla_batches
  UNION ALL SELECT "Year", 'RI', 'ri_rla', contest_name, CASE WHEN is_sum THEN 0 ELSE 1 END, variance FROM rhode_island_audits
  UNION ALL SELECT "Year", 'GA', 'ga_rla', contest_name, 1, variance FROM ga_rla_audits
  -- North Carolina has a row for each candidate in a sample.
  UNION ALL SELECT "Year", 'NC', 'nc_sample_audit', contest_name,
    CASE WHEN row_number() OVER (PARTITION BY "Year", county_fips_2022, precinct_or_site ORDER BY contest_name) = 1 THEN 1 ELSE 0 END, variance
  FROM nc_sample_audit
)
SELECT "Year", state AS "State_Abbr", source, count(DISTINCT contest_name) AS contests,
       sum(batch) AS batches, coalesce(sum(abs(variance)), 0.0) AS variance
FROM checks
GROUP BY "Year", state, source
UNION ALL
SELECT "Year", 'NM', 'nm_audit_pdf', CAST(coalesce(sum(audit_contests_checked), 0.0) AS BIGINT),
       CAST(coalesce(sum(audit_precincts_checked), 0.0) AS BIGINT), coalesce(sum(abs(audit_abs_variance_total)), 0.0)
FROM nm_vr_audits
WHERE record_type IS NULL OR code(record_type) LIKE '%audit%'
GROUP BY "Year"
