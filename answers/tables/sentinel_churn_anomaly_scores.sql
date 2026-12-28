-- How unusual each county's voter removals are. The model ran on an older copy of the federal survey,
-- so a county keeps its scores only where today's survey still gives the same removal rate. A county scored
-- from two copies of its voter list keeps them only where the lists give that rate and show enough voters behind it.
WITH scores AS (
  SELECT s.*, s.unusual_score IS NOT NULL
              AND CASE WHEN s.source = 'sentinel_roll_panel' THEN c.sentinel_churn_anomaly_z ELSE m.voter_churn_rate END IS NOT NULL AS is_current
  FROM voter_removal_scores s
  LEFT JOIN mart_3_list_maintenance_policy m ON m."Year" = s."Year" AND m.county_fips_2022 = s.county_fips_2022
  LEFT JOIN voter_roll_churn c ON c."Year" = s."Year" AND c.county_fips_2022 = s.county_fips_2022
)
SELECT "Year", county_fips_2022, "State_Abbr", source AS data_source_tier, eric_status, days AS window_days,
       CASE WHEN is_current THEN removal_rate END AS observed_removal_rate, expected_rate AS expected_demographic_churn_rate,
       CASE WHEN is_current THEN unusual_score END AS excess_churn_zscore,
       CASE WHEN is_current THEN modeled_rate END AS eb_posterior_churn_rate, CASE WHEN is_current THEN modeled_low END AS eb_ci90_low,
       CASE WHEN is_current THEN modeled_high END AS eb_ci90_high, CASE WHEN is_current THEN reason_mix_score END AS nmf_reconstruction_residual,
       CASE WHEN is_current THEN is_unusual END AS is_churn_anomaly_flag
FROM scores
