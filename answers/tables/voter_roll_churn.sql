-- How many voters left each county's list, and how unusual that is. Gaps between racial groups use
-- only the race that voters gave themselves, and only groups of 11 or more voters.
WITH changes AS (
  SELECT *, CAST(left(last_date, 4) AS BIGINT) AS cycle, race <> 'ALL' AS is_by_race,
         CAST(CAST(last_date AS DATE) - CAST(first_date AS DATE) AS BIGINT) AS days
  FROM voter_list_changes
  WHERE change <> 'new_registrant'
), panel AS (
  SELECT cycle, county_fips_2022, max(days) AS days, max(first_date) AS t0, max(last_date) AS t1, min(license) AS license,
         max(share) FILTER (WHERE race = 'ALL' AND change = 'active_to_removed') AS churn_rate
  FROM changes
  GROUP BY cycle, county_fips_2022
), race_rates AS (
  SELECT cycle, county_fips_2022, race,
         coalesce(sum(voters) FILTER (WHERE change LIKE '%_to_removed' OR change LIKE '%_to_dropped_from_file'), 0.0) AS removed,
         sum(voters) AS voters
  FROM changes
  WHERE is_by_race
  GROUP BY cycle, county_fips_2022, race
  HAVING NOT bool_or(is_hidden) AND count(voters) = count(*)
), gaps AS (
  SELECT cycle, county_fips_2022,
         max(removed / voters) FILTER (WHERE race = 'WHITE') AS white,
         max(removed / voters) FILTER (WHERE race = 'BLACK') AS black,
         max(removed / voters) FILTER (WHERE race = 'HISPANIC') AS hispanic
  FROM race_rates
  WHERE removed = 0 OR removed >= 11
  GROUP BY cycle, county_fips_2022
)
SELECT s."Year", s.county_fips_2022,
       coalesce(s.removal_rate, p.churn_rate) AS voter_churn_rate,
       s.expected_rate AS sentinel_expected_churn_rate,
       s.modeled_rate AS sentinel_eb_posterior_churn_rate,
       s.unusual_score AS sentinel_churn_anomaly_z,
       s.reason_mix_score AS sentinel_nmf_residual,
       CASE WHEN s.unusual_score IS NOT NULL THEN s.is_unusual END AS sentinel_churn_anomaly_flag,
       s.source AS sentinel_data_source_tier, s.eric_status AS sentinel_eric_status, s.days AS sentinel_interval_days,
       p.t0 AS sentinel_snapshot_t0_date, p.t1 AS sentinel_snapshot_t1_date,
       (g.black - g.white) * 100.0 AS sentinel_black_vs_white_removal_gap_pp,
       (g.hispanic - g.white) * 100.0 AS sentinel_hisp_vs_white_removal_gap_pp,
       CASE WHEN g.white IS NOT NULL AND coalesce(g.black, g.hispanic) IS NOT NULL THEN 'self_reported' END AS sentinel_race_disparity_source,
       coalesce(p.license, 'EAVS_PUBLIC_DOMAIN') AS sentinel_source_license
FROM voter_removal_scores s
LEFT JOIN panel p ON s.source = 'sentinel_roll_panel' AND p.cycle = s."Year" AND p.county_fips_2022 = s.county_fips_2022
LEFT JOIN gaps g ON g.cycle = s."Year" AND g.county_fips_2022 = s.county_fips_2022
