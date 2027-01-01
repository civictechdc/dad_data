-- How counties kept their voter rolls up to date, with the rules and politics around it.
WITH rates AS (
  SELECT "Year", "State_Abbr", county_fips_2022, bool_or(is_partial) AS rate_is_partial,
         max(value) FILTER (WHERE rate = 'removed') AS removed_rate,
         max(part) FILTER (WHERE rate = 'removed') AS removed,
         max(whole) FILTER (WHERE rate = 'removed') AS registered,
         max(value) FILTER (WHERE rate = 'removed_nonvoting') AS nonvoting_rate,
         max(value) FILTER (WHERE rate = 'noticed') AS noticed_rate,
         max(value) FILTER (WHERE rate = 'notice_unreturned') AS eavs_confnotc_unreturned_share,
         max(value) FILTER (WHERE rate = 'notice_undeliverable') AS eavs_confnotc_undeliverable_share,
         max(value) FILTER (WHERE rate = 'notice_update') AS eavs_confnotc_update_share,
         max(value) FILTER (WHERE rate = 'notice_nochange') AS eavs_confnotc_nochange_share,
         max(value) FILTER (WHERE rate = 'active') AS active_rate
  FROM county_rates
  WHERE topic = 'registration'
  GROUP BY "Year", "State_Abbr", county_fips_2022
), notices AS (
  SELECT "Year", "State_Abbr",
         -- Two years of notices can exceed the end-of-cycle voter count.
         CASE WHEN confnotc_rate_of_registered BETWEEN 0 AND 1
              THEN confnotc_rate_of_registered END AS state_confnotc_rate_of_registered,
         confnotc_rate_of_registered > 1 AS state_confnotc_rate_exceeds_one_flag,
         confnotc_unreturned_share AS state_confnotc_unreturned_share,
         confnotc_undeliverable_share AS state_confnotc_undeliverable_share,
         confnotc_update_share AS state_confnotc_update_share,
         confnotc_nochange_share AS state_confnotc_nochange_share,
         confnotc_share_sum_exceeds_one_flag AS state_confnotc_share_sum_exceeds_one_flag
  FROM state_survey_ratios
), ky AS (
  SELECT "Year", "State_Abbr", sum(total_removals) AS state_nvra_removals_statewide
  FROM ky_removals_monthly GROUP BY "Year", "State_Abbr"
), eric_states AS (
  SELECT "Year", "State_Abbr", max(eric_status) AS state_status
  FROM eric_exit_registration WHERE county_fips_2022 IS NULL GROUP BY "Year", "State_Abbr"
), membership AS (
  -- The policy survey, or the ERIC timeline it was built from for years without a survey.
  SELECT * FROM policy_survey
  UNION ALL
  SELECT e."Year", e."State_Abbr", e.eric_member_election_day, e.eric_member_intercycle
  FROM eric_membership e
  LEFT ANTI JOIN policy_survey p ON p."Year" = e."Year" AND p."State_Abbr" = e."State_Abbr"
), joined AS (
  SELECT c.*, r.* EXCEPT ("Year", "State_Abbr", county_fips_2022),
         n.* EXCEPT ("Year", "State_Abbr"), q.* EXCEPT ("Year", "State_Abbr"),
         m.* EXCEPT ("Year", "State_Abbr"),
         p."Year" IS NOT NULL AS has_policy_survey,
         v.* EXCEPT ("Year", "State_Abbr"), i.* EXCEPT ("Year", "State_Abbr"),
         g.overall AS map_overall_score,
         -- The published field uses a signed fraction despite its historical suffix.
         CASE WHEN g.most_possible > 0 AND abs(g.overall) <= g.most_possible
              THEN g.overall / g.most_possible END AS map_overall_score_pct,
         g.year_read AS map_score_year,
         j.* EXCEPT ("Year", "State_Abbr"),
         w.* EXCEPT ("Year", county_fips_2022, county_source), k.state_nvra_removals_statewide,
         coalesce(w.county_source, CASE WHEN k."Year" IS NOT NULL THEN 'ky_removals' END) AS state_nvra_source,
         CASE WHEN w."Year" IS NOT NULL THEN 'county' WHEN k."Year" IS NOT NULL THEN 'state' END AS state_nvra_geo_level,
         x.* EXCEPT ("Year", county_fips_2022, churn_components_complete),
         x.churn_components_complete IS TRUE AS churn_components_complete,
         s.* EXCEPT ("Year", county_fips_2022), l.* EXCEPT ("Year", "State_Abbr"),
         d.score AS jansa_dori_score, d."Year" IS NOT NULL AS has_jansa_dori,
         z.* EXCEPT ("Year", county_fips_2022, county_status),
         coalesce(z.county_status, y.state_status) AS eric_panel_eric_membership_status,
         e.zero_removals, e.zero_notices,
         f.registration_error IS TRUE OR c.excluded_share >= 0.10 AS registration_error,
         f.voter_roll_error IS TRUE OR c.excluded_share >= 0.10 AS voter_roll_error
  FROM county_totals c
  LEFT JOIN rates r ON r."Year" = c."Year" AND r."State_Abbr" = c."State_Abbr" AND r.county_fips_2022 = c.county_fips_2022
  LEFT JOIN state_errors e ON e."Year" = c."Year" AND e."State_Abbr" = c."State_Abbr"
  LEFT JOIN county_errors f
    ON f."Year" = c."Year" AND f."State_Abbr" = c."State_Abbr" AND f.county_fips_2022 = c.county_fips_2022
  LEFT JOIN notices n ON n."Year" = c."Year" AND n."State_Abbr" = c."State_Abbr"
  LEFT JOIN notice_reasons q ON q."Year" = c."Year" AND q."State_Abbr" = c."State_Abbr"
  LEFT JOIN policy_survey p ON p."Year" = c."Year" AND p."State_Abbr" = c."State_Abbr"
  LEFT JOIN membership m ON m."Year" = c."Year" AND m."State_Abbr" = c."State_Abbr"
  LEFT JOIN covi v ON v."Year" = c."Year" AND v."State_Abbr" = c."State_Abbr"
  LEFT JOIN sdi_2_0 i ON i."Year" = c."Year" AND i."State_Abbr" = c."State_Abbr"
  LEFT JOIN map_policy_scores g ON c."Year" >= 2024 AND g."State_Abbr" = c."State_Abbr"
  LEFT JOIN jloffredo j ON j."Year" = c."Year" AND j."State_Abbr" = c."State_Abbr"
  LEFT JOIN state_removals w ON w."Year" = c."Year" AND w.county_fips_2022 = c.county_fips_2022
  LEFT JOIN ky k ON k."Year" = c."Year" AND k."State_Abbr" = c."State_Abbr"
  LEFT JOIN expected_churn x ON x."Year" = c."Year" AND x.county_fips_2022 = c.county_fips_2022
  -- sentinel_roll_panel rows are currently Year = 2026 and intentionally do not join onto Year <= 2024 EAVS
  -- cycles (no 2026 look-ahead onto 2024); racial-gap columns populate once EAVS 2026 lands.
  LEFT JOIN voter_roll_churn s ON s."Year" = c."Year" AND s.county_fips_2022 = c.county_fips_2022
  LEFT JOIN law_in_force l ON l."Year" = c."Year" AND l."State_Abbr" = c."State_Abbr"
  LEFT JOIN difficulty_of_registration_index d
    ON d."Year" = c."Year" AND d."State_Abbr" = c."State_Abbr" AND d."State_Abbr" <> 'DC' AND d."Year" <= 2024
  LEFT JOIN eric_panel_county z ON z."Year" = c."Year" AND z.county_fips_2022 = c.county_fips_2022
  LEFT JOIN eric_states y ON y."Year" = c."Year" AND y."State_Abbr" = c."State_Abbr"
), checked AS (
  SELECT *,
         -- Two years of expected churn, compounded.
         CASE WHEN churn_components_complete AND expected_natural_churn_rate > 0 AND expected_natural_churn_rate <= 1
                   AND NOT zero_removals AND NOT registration_error
              THEN expected_natural_churn_rate * (2.0 - expected_natural_churn_rate) END AS two_year_churn,
         unless(zero_removals OR registration_error, removed_rate) AS eavs_purge_rate_tot,
         -- The scores are made from a saved copy of the survey's removals, so they only count while the two agree.
         voter_roll_error OR sentinel_data_source_tier = 'eavs_a12_national'
           AND (abs(voter_churn_rate - unless(zero_removals OR registration_error, removed_rate)) <= 0.000001) IS NOT TRUE
           AS score_error,
         excluded_share > 0 OR rate_is_partial IS TRUE OR array_has_any(partly, make_array(
           'regist_tot', 'regist_actv', 'regist_inctv', 'remov_tot', 'remov_moved', 'remov_death', 'remov_convic',
           'remov_novote', 'confnotc_tot', 'confnotc_udeliv', 'confnotc_unret', 'confnotc_nochange', 'confnotc_update')) AS is_partly,
         (coalesce(eavs_confnotc_unret, 0.0) + coalesce(eavs_confnotc_udeliv, 0.0) + coalesce(eavs_confnotc_nochange, 0.0)
          + CASE WHEN "Year" >= 2024 THEN coalesce(eavs_confnotc_update, 0.0) ELSE 0.0 END
          + coalesce(eavs_confnotc_invalid, 0.0) > eavs_confnotc_tot) IS TRUE
           OR (coalesce(eavs_confnotc_unreturned_share, 0.0) + coalesce(eavs_confnotc_undeliverable_share, 0.0)
               + coalesce(eavs_confnotc_nochange_share, 0.0) + coalesce(eavs_confnotc_update_share, 0.0) > 1.0 + 1e-9) IS TRUE AS notice_outcomes_bad
  FROM joined
)
SELECT * EXCEPT (eavs_confnotc_update, eavs_confnotc_unreturned_share, eavs_confnotc_undeliverable_share,
                 eavs_confnotc_update_share, eavs_confnotc_nochange_share,
                 voter_churn_rate, sentinel_expected_churn_rate, sentinel_eb_posterior_churn_rate,
                 sentinel_churn_anomaly_z, sentinel_nmf_residual, sentinel_churn_anomaly_flag),
       is_partly OR dropped_muni_voter_share > 0 AS is_partial_county_reporting,
       county_completeness(dropped_muni_voter_share, is_partly) AS county_rollup_completeness_tier,
       excluded_share AS excluded_errata_voter_share,
       eavs_remov_convic AS eavs_remov_convic_a12d,
       eavs_remov_novote AS eavs_remov_novote_a12e,
       coalesce(eavs_remov_novote, eavs_remov_convic) IS NOT NULL AS eavs_a12e_verified_not_a12d,
       CASE WHEN "Year" >= 2024 THEN eavs_confnotc_update END AS eavs_confnotc_update,
       unless(notice_outcomes_bad, eavs_confnotc_unreturned_share) AS eavs_confnotc_unreturned_share,
       unless(notice_outcomes_bad, eavs_confnotc_undeliverable_share) AS eavs_confnotc_undeliverable_share,
       unless(notice_outcomes_bad, eavs_confnotc_update_share) AS eavs_confnotc_update_share,
       unless(notice_outcomes_bad, eavs_confnotc_nochange_share) AS eavs_confnotc_nochange_share,
       unless(zero_removals OR registration_error OR (eavs_remov_novote > eavs_remov_tot) IS TRUE
              OR (eavs_remov_tot > eavs_regist_tot) IS TRUE
              OR (nonvoting_rate > removed_rate) IS TRUE, nonvoting_rate) AS eavs_a12e_nonvoting_removal_rate,
       unless(zero_notices OR registration_error, noticed_rate) AS eavs_confnotc_rate_of_registered,
       unless(registration_error, active_rate) AS eavs_active_share_of_registered,
       removed_rate / two_year_churn AS purge_vs_expected_churn_ratio,
       removed - registered * two_year_churn AS excess_removals_above_churn,
       removed_rate / two_year_churn > 2 AS excess_purge_anomaly_flag,
       unless(score_error, voter_churn_rate) AS voter_churn_rate,
       unless(score_error, sentinel_expected_churn_rate) AS sentinel_expected_churn_rate,
       unless(score_error, sentinel_eb_posterior_churn_rate) AS sentinel_eb_posterior_churn_rate,
       unless(score_error, sentinel_churn_anomaly_z) AS sentinel_churn_anomaly_z,
       unless(score_error, sentinel_nmf_residual) AS sentinel_nmf_residual,
       CASE WHEN NOT score_error THEN sentinel_churn_anomaly_flag END AS sentinel_churn_anomaly_flag
FROM checked
