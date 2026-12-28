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
         -- Align numerator/denominator with race_rates (all_attrition: %_to_removed / %_to_dropped_from_file)
         -- and enforce two-sided k >= 11 on both removed counts and retained complements.
         CASE WHEN coalesce(all_hidden, true) IS FALSE AND all_complete AND all_voters >= 11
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
), race_ranked AS (
  -- Within-county complementary suppression across race marginals: if exactly one race subgroup is
  -- primary-suppressed, also suppress the next-smallest unsuppressed race so 0 county-year strata
  -- expose a single suppressed marginal reconstructible from county totals.
  SELECT *,
         count(*) FILTER (WHERE is_suppressed) OVER (PARTITION BY cycle, county_fips_2022) AS primary_suppressed_count,
         row_number() OVER (
           PARTITION BY cycle, county_fips_2022, is_suppressed
           ORDER BY removed ASC, voters ASC, race ASC
         ) AS smallest_rank
  FROM race_screened
), race_complementary AS (
  SELECT *,
         is_suppressed OR (primary_suppressed_count = 1 AND NOT is_suppressed AND smallest_rank = 1) AS final_suppressed
  FROM race_ranked
), gaps AS (
  SELECT cycle, county_fips_2022,
         count(*) FILTER (WHERE final_suppressed) AS suppressed_race_count,
         max(removed / voters) FILTER (WHERE NOT final_suppressed AND race = 'WHITE') AS white,
         max(removed / voters) FILTER (WHERE NOT final_suppressed AND race = 'BLACK') AS black,
         max(removed / voters) FILTER (WHERE NOT final_suppressed AND race = 'HISPANIC') AS hispanic
  FROM race_complementary
  GROUP BY cycle, county_fips_2022
), screened_gaps AS (
  -- On sentinel_roll_panel rows, panel's aligned all_attrition + two-sided k >= 11 rate governs;
  -- never fall back to upstream s.removal_rate when panel suppresses a row.
  SELECT s."Year", s.county_fips_2022,
         CASE WHEN s.source = 'sentinel_roll_panel' AND p.cycle IS NOT NULL THEN p.churn_rate
              ELSE coalesce(s.removal_rate, p.churn_rate) END AS voter_churn_rate,
         s.expected_rate AS sentinel_expected_churn_rate,
         s.modeled_rate AS sentinel_eb_posterior_churn_rate,
         s.unusual_score AS sentinel_churn_anomaly_z,
         s.reason_mix_score AS sentinel_nmf_residual,
         CASE WHEN s.unusual_score IS NOT NULL THEN s.is_unusual END AS sentinel_churn_anomaly_flag,
         s.source AS sentinel_data_source_tier, s.eric_status AS sentinel_eric_status, s.days AS sentinel_interval_days,
         p.t0 AS sentinel_snapshot_t0_date, p.t1 AS sentinel_snapshot_t1_date,
         g.suppressed_race_count, g.white, g.black, g.hispanic,
         coalesce(p.license, 'EAVS_PUBLIC_DOMAIN') AS sentinel_source_license
  FROM voter_removal_scores s
  LEFT JOIN panel p ON s.source = 'sentinel_roll_panel' AND p.cycle = s."Year" AND p.county_fips_2022 = s.county_fips_2022
  LEFT JOIN gaps g ON g.cycle = s."Year" AND g.county_fips_2022 = s.county_fips_2022
), final_gaps AS (
  -- If a degenerate single-race county-year still has 1 suppressed subgroup alongside a county total rate,
  -- withhold racial gaps so the masked subgroup cannot be recovered by differencing.
  SELECT "Year", county_fips_2022,
         voter_churn_rate,
         sentinel_expected_churn_rate,
         sentinel_eb_posterior_churn_rate,
         sentinel_churn_anomaly_z,
         sentinel_nmf_residual,
         sentinel_churn_anomaly_flag,
         sentinel_data_source_tier, sentinel_eric_status, sentinel_interval_days,
         sentinel_snapshot_t0_date, sentinel_snapshot_t1_date,
         CASE WHEN NOT (suppressed_race_count = 1 AND voter_churn_rate IS NOT NULL) THEN white END AS white_rate,
         CASE WHEN NOT (suppressed_race_count = 1 AND voter_churn_rate IS NOT NULL) THEN black END AS black_rate,
         CASE WHEN NOT (suppressed_race_count = 1 AND voter_churn_rate IS NOT NULL) THEN hispanic END AS hispanic_rate,
         sentinel_source_license
  FROM screened_gaps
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
       CASE WHEN white_rate IS NOT NULL AND coalesce(black_rate, hispanic_rate) IS NOT NULL THEN 'state_voter_file_legacy' END AS sentinel_race_taxonomy_vintage,
       sentinel_source_license
FROM final_gaps
