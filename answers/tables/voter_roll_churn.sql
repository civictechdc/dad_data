-- How many voters left each county's list, and how unusual that is. Gaps between racial groups use
-- only the race that voters gave themselves, and only groups of 11 or more voters.
WITH changes AS (
  SELECT *, CAST(left(last_date, 4) AS BIGINT) AS cycle, race <> 'ALL' AS is_by_race,
         CAST(CAST(last_date AS DATE) - CAST(first_date AS DATE) AS BIGINT) AS days
  FROM voter_list_changes
  WHERE change <> 'new_registrant'
), panel_raw AS (
  SELECT cycle, county_fips_2022, max(days) AS days, max(first_date) AS t0, max(last_date) AS t1, min(license) AS license,
         bool_or(is_hidden) FILTER (WHERE race = 'ALL') AS all_hidden,
         count(voters) FILTER (WHERE race = 'ALL') = count(*) FILTER (WHERE race = 'ALL') AS all_complete,
         sum(voters) FILTER (WHERE race = 'ALL') AS all_voters,
         coalesce(sum(voters) FILTER (WHERE race = 'ALL' AND (change LIKE '%_to_removed' OR change LIKE '%_to_dropped_from_file')), 0.0) AS all_removed
  FROM changes
  GROUP BY cycle, county_fips_2022
), panel AS (
  SELECT cycle, county_fips_2022, days, t0, t1, license,
         -- Use the exact same removed/dropped numerator and denominator definition as race_rates, with two-sided k >= 11
         -- (suppressing both small removed counts and small retained complements).
         CASE WHEN NOT all_hidden AND all_complete AND all_voters >= 11
                   AND (all_removed = 0 OR all_removed >= 11)
                   AND (all_voters - all_removed = 0 OR all_voters - all_removed >= 11)
              THEN all_removed / all_voters END AS churn_rate
  FROM panel_raw
), race_rates AS (
  SELECT cycle, county_fips_2022, race,
         coalesce(sum(voters) FILTER (WHERE change LIKE '%_to_removed' OR change LIKE '%_to_dropped_from_file'), 0.0) AS removed,
         sum(voters) AS voters,
         bool_or(is_hidden) OR count(voters) <> count(*) AS raw_suppressed
  FROM changes
  WHERE is_by_race
  GROUP BY cycle, county_fips_2022, race
), race_screened AS (
  SELECT *,
         raw_suppressed OR voters IS NULL OR voters < 11
           OR (removed > 0 AND removed < 11)
           OR (voters - removed > 0 AND voters - removed < 11) AS is_suppressed
  FROM race_rates
), gaps AS (
  SELECT cycle, county_fips_2022,
         count(*) FILTER (WHERE is_suppressed) AS suppressed_race_count,
         max(removed / voters) FILTER (WHERE NOT is_suppressed AND race = 'WHITE') AS white,
         max(removed / voters) FILTER (WHERE NOT is_suppressed AND race = 'BLACK') AS black,
         max(removed / voters) FILTER (WHERE NOT is_suppressed AND race = 'HISPANIC') AS hispanic
  FROM race_screened
  GROUP BY cycle, county_fips_2022
), final_gaps AS (
  -- Complementary suppression: if a single race subgroup is masked and a county total rate is published,
  -- withhold racial gaps so the masked subgroup cannot be recovered by differencing against removal_rate.
  SELECT s."Year", s.county_fips_2022,
         coalesce(s.removal_rate, p.churn_rate) AS voter_churn_rate,
         s.expected_rate AS sentinel_expected_churn_rate,
         s.modeled_rate AS sentinel_eb_posterior_churn_rate,
         s.unusual_score AS sentinel_churn_anomaly_z,
         s.reason_mix_score AS sentinel_nmf_residual,
         CASE WHEN s.unusual_score IS NOT NULL THEN s.is_unusual END AS sentinel_churn_anomaly_flag,
         s.source AS sentinel_data_source_tier, s.eric_status AS sentinel_eric_status, s.days AS sentinel_interval_days,
         p.t0 AS sentinel_snapshot_t0_date, p.t1 AS sentinel_snapshot_t1_date,
         CASE WHEN NOT (g.suppressed_race_count = 1 AND coalesce(s.removal_rate, p.churn_rate) IS NOT NULL)
              THEN g.white END AS white_rate,
         CASE WHEN NOT (g.suppressed_race_count = 1 AND coalesce(s.removal_rate, p.churn_rate) IS NOT NULL)
              THEN g.black END AS black_rate,
         CASE WHEN NOT (g.suppressed_race_count = 1 AND coalesce(s.removal_rate, p.churn_rate) IS NOT NULL)
              THEN g.hispanic END AS hispanic_rate,
         coalesce(p.license, 'EAVS_PUBLIC_DOMAIN') AS sentinel_source_license
  FROM voter_removal_scores s
  LEFT JOIN panel p ON s.source = 'sentinel_roll_panel' AND p.cycle = s."Year" AND p.county_fips_2022 = s.county_fips_2022
  LEFT JOIN gaps g ON g.cycle = s."Year" AND g.county_fips_2022 = s.county_fips_2022
)
SELECT "Year", county_fips_2022,
       voter_churn_rate,
       sentinel_expected_churn_rate,
       sentinel_eb_posterior_churn_rate,
       sentinel_churn_anomaly_z,
       sentinel_nmf_residual,
       sentinel_churn_anomaly_flag,
       sentinel_data_source_tier, sentinel_eric_status, sentinel_interval_days,
       sentinel_snapshot_t0_date, sentinel_snapshot_t1_date,
       (black_rate - white_rate) * 100.0 AS sentinel_black_vs_white_removal_gap_pp,
       (hispanic_rate - white_rate) * 100.0 AS sentinel_hisp_vs_white_removal_gap_pp,
       CASE WHEN white_rate IS NOT NULL AND coalesce(black_rate, hispanic_rate) IS NOT NULL THEN 'self_reported' END AS sentinel_race_disparity_source,
       sentinel_source_license
FROM final_gaps
