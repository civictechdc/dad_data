-- Polling places, poll workers, drop boxes and how long people waited.
WITH rates AS (
  SELECT "Year", "State_Abbr", county_fips_2022, bool_or(is_partial) AS rate_is_partial,
         max(value) FILTER (WHERE rate = 'dropbox_returned') AS eavs_dropbox_mail_return_share,
         max(value) FILTER (WHERE rate = 'new_pollworkers') AS eavs_new_pollworker_share,
         max(value) FILTER (WHERE rate = 'dropboxes') * 100000.0 AS eavs_dropboxes_per_100k_registered
  FROM county_rates
  WHERE topic = 'polling'
  GROUP BY "Year", "State_Abbr", county_fips_2022
), publici AS (
  SELECT "Year", "State_Abbr", CASE WHEN count(distinct_site_count) = count(*) THEN sum(distinct_site_count) END AS publici_state_site_count,
         sum(distinct_precinct_count) AS publici_state_precinct_count
  FROM listed_polling_places
  GROUP BY "Year", "State_Abbr"
), spae_places AS (
  SELECT "Year", "State_Abbr", wait_mean_minutes AS spae_state_wait_mean_minutes, wait_over_30m_share AS spae_state_wait_over_30m_share,
         polling_place_difficult_share AS spae_state_polling_difficult_share, reg_problem_rate AS spae_state_reg_problem_rate,
         confidence_own_share AS spae_state_confidence_own_share
  FROM spae_state
), spae AS (
  SELECT "Year", county_fips_2022, unweighted_n AS spae_county_unweighted_n, wait_mean_minutes AS spae_county_wait_mean_minutes,
         wait_over_30m_share AS spae_county_wait_over_30m_share, polling_place_difficult_share AS spae_county_polling_difficult_share,
         equipment_problem_rate AS spae_county_equipment_problem_rate
  FROM spae_county
), weather AS (
  SELECT "Year", county_fips_2022, rain_mm AS ghcn_ed_prcp_mean_mm, rainy AS ghcn_ed_rain_any_flag, heavy_rain AS ghcn_ed_heavy_rain_flag,
         high_c AS ghcn_ed_tmax_mean_c, low_c AS ghcn_ed_tmin_mean_c, freezing AS ghcn_ed_freeze_flag,
         early_rain_mm AS ghcn_ev_prcp_mean_daily_mm, early_rainy_share AS ghcn_ev_rainy_day_share
  FROM election_weather
), commuting AS (
  SELECT county_fips_2022, resident_workers AS acs_resident_workers, workers_at_jobs_in_county AS acs_workers_at_jobs_in_county,
         jobs_to_resident_workers AS acs_jobs_to_resident_workers, work_outside_county_share AS acs_work_outside_county_share,
         work_outside_state_share AS acs_work_outside_state_share, commute_in_share AS acs_commute_in_share,
         acs_end_year AS acs_commuting_end_year
  FROM census_commuting
), modeled AS (
  -- Modeled waits are shown only when the model passed its own test.
  SELECT "Year", county_fips_2022,
         CASE WHEN mrp_kill_gate_passed AND NOT mrp_point_estimates_killed
              THEN mrp_wait_mean_minutes END AS mrp_wait_minutes_mean,
         coalesce(mrp_kill_gate_passed, NOT mrp_point_estimates_killed) AS mrp_kill_gate_passed,
         CASE WHEN mrp_kill_gate_passed AND NOT mrp_point_estimates_killed
              THEN 'mrp_validated' ELSE 'descriptive_shock_and_telemetry_only' END AS model_mode
  FROM polling_wait_times_mrp_county
), checkins AS (
  SELECT TRY_CAST(left(election_date, 4) AS BIGINT) AS "Year", county_fips_2022,
         sum(checkins_count) FILTER (WHERE code(voting_phase) = 'election_day') AS tenex_ed_checkins_total
  FROM tenex_checkins
  GROUP BY 1, 2
), nc AS (
  SELECT "Year", county_fips_2022, count(*) AS nc_polling_site_count, avg(CASE WHEN is_used_next_time THEN 0.0 WHEN NOT is_used_next_time THEN 1.0 END) AS nc_polling_site_exit_rate_next_cycle
  FROM (SELECT DISTINCT "Year", county_fips_2022, place, is_used_next_time FROM nc_polling_places) p
  GROUP BY "Year", county_fips_2022
), joined AS (
  SELECT c.*, r.* EXCEPT ("Year", "State_Abbr", county_fips_2022),
         q.dropbox_mail_return_share AS state_dropbox_mail_return_share,
         q.dropboxes_per_100k_registered AS state_dropboxes_per_100k_registered,
         p.* EXCEPT ("Year", "State_Abbr"), g.* EXCEPT (county_fips_2022), f.* EXCEPT ("Year", county_fips_2022),
         a.* EXCEPT ("Year", "State_Abbr"), b.* EXCEPT ("Year", county_fips_2022), h.* EXCEPT ("Year", county_fips_2022, ces_county_vv_turnout_rate),
         -- A state where the study found under 20% of people on the voter file wasn't matched to it.
         unless(coalesce(i.ces_state_vv_turnout_rate, 0) < 0.2, h.ces_county_vv_turnout_rate) AS ces_county_vv_turnout_rate,
         unless(i.ces_state_vv_turnout_rate < 0.2, i.ces_state_vv_turnout_rate) AS ces_state_vv_turnout_rate,
         i.* EXCEPT ("Year", "State_Abbr", ces_state_vv_turnout_rate), w.* EXCEPT ("Year", county_fips_2022), l.* EXCEPT (county_fips_2022),
         k.* EXCEPT ("Year", county_fips_2022), t.* EXCEPT ("Year", county_fips_2022), m.* EXCEPT ("Year", county_fips_2022, model_mode),
         coalesce(m.model_mode, CASE WHEN t."Year" IS NOT NULL THEN 'telemetry_only' END) AS wait_model_mode,
         CASE WHEN h.ces_is_split IS NOT NULL OR k.shock_is_split IS NOT NULL
              THEN h.ces_is_split IS TRUE OR k.shock_is_split IS TRUE END AS ces_geo_bridged_ct_flag,
         d.minutes AS chen_2016_wait_min_ebayes, d.racial_gap_minutes AS chen_2016_wait_racial_gap_ebayes, d.phones AS chen_2016_wait_n,
         d.county_fips_2020 IS NOT NULL AS has_chen_2016_wait_times,
         x.tenex_ed_checkins_total, x."Year" IS NOT NULL AS tenex_hourly_telemetry_available_flag,
         y.* EXCEPT ("Year", county_fips_2022), u.* EXCEPT ("Year", county_fips_2022),
         v.voters AS in_person, v.matched_voters, v.workers AS matched_workers, e.pollworker_floor, e.pollworker_swap, e.zero_pollworkers,
         z.pollworker_swap IS TRUE AS county_pollworker_swap
  FROM county_totals c
  LEFT JOIN rates r ON r."Year" = c."Year" AND r."State_Abbr" = c."State_Abbr" AND r.county_fips_2022 = c.county_fips_2022
  LEFT JOIN in_person_voters v ON v."Year" = c."Year" AND v."State_Abbr" = c."State_Abbr" AND v.county_fips_2022 = c.county_fips_2022
  LEFT JOIN state_errors e ON e."Year" = c."Year" AND e."State_Abbr" = c."State_Abbr"
  LEFT JOIN county_errors z
    ON z."Year" = c."Year" AND z."State_Abbr" = c."State_Abbr" AND z.county_fips_2022 = c.county_fips_2022
  LEFT JOIN state_survey_ratios q ON q."Year" = c."Year" AND q."State_Abbr" = c."State_Abbr"
  LEFT JOIN publici p ON p."Year" = c."Year" AND p."State_Abbr" = c."State_Abbr"
  LEFT JOIN registry_sites g ON c."Year" >= 2024 AND g.county_fips_2022 = c.county_fips_2022
  LEFT JOIN polling_place_lists f ON f."Year" = c."Year" AND f.county_fips_2022 = c.county_fips_2022
  LEFT JOIN spae_places a ON a."Year" = c."Year" AND a."State_Abbr" = c."State_Abbr"
  LEFT JOIN spae b ON b."Year" = c."Year" AND b.county_fips_2022 = c.county_fips_2022
  LEFT JOIN ces_county_rates h ON h."Year" = c."Year" AND h.county_fips_2022 = c.county_fips_2022
  LEFT JOIN ces_state i ON i."Year" = c."Year" AND i."State_Abbr" = c."State_Abbr"
  LEFT JOIN weather w ON w."Year" = c."Year" AND w.county_fips_2022 = c.county_fips_2022
  LEFT JOIN commuting l ON c."Year" >= 2020 AND l.county_fips_2022 = c.county_fips_2022
  LEFT JOIN polling_shocks k ON k."Year" = c."Year" AND k.county_fips_2022 = c.county_fips_2022
  LEFT JOIN live_wait_times t ON t."Year" = c."Year" AND t.county_fips_2022 = c.county_fips_2022
  LEFT JOIN modeled m ON m."Year" = c."Year" AND m.county_fips_2022 = c.county_fips_2022
  LEFT JOIN smartphone_wait_times_2016 d
    ON c."Year" = 2016 AND coalesce(d."Year", 2016) = 2016 AND d.county_fips_2020 = c.county_fips_2020
       AND c.county_fips_2022 NOT BETWEEN '09110' AND '09190'
  LEFT JOIN checkins x ON x."Year" = c."Year" AND x."Year" IN (2024, 2026) AND x.county_fips_2022 = c.county_fips_2022
  LEFT JOIN nc y ON y."Year" = c."Year" AND y.county_fips_2022 = c.county_fips_2022
  LEFT JOIN county_rurality u ON u."Year" = c."Year" AND u.county_fips_2022 = c.county_fips_2022
), checked AS (
  SELECT *, -- Voters and poll workers of the same offices, which must have at least half of the county's workers.
         CASE WHEN eavs_pworker_tot >= 1 AND matched_workers >= eavs_pworker_tot / 2 THEN matched_voters / matched_workers END AS voters_per_worker,
         rate_is_partial IS TRUE OR array_has_any(partly, make_array(
           'turnout_tot', 'turnout_ed', 'turnout_ev', 'turnout_mail', 'regist_actv', 'regist_tot', 'mail_ret', 'dropbox_tot',
           'mail_ret_dropbox_tot', 'pworker_tot', 'pworker_new', 'pollplace_ed_tot')) AS is_partly
  FROM joined
)
SELECT * EXCEPT (has_upstream_errata_flag),
       has_upstream_errata_flag OR pollworker_floor AS has_upstream_errata_flag,
       is_partly OR dropped_muni_voter_share > 0 AS is_partial_county_reporting,
       county_completeness(dropped_muni_voter_share, is_partly) AS county_rollup_completeness_tier,
       0.0 AS excluded_errata_voter_share,
       pollworker_floor AS eavs_pworker_statutory_floor_flag,
       -- Hidden where the counts are known to be wrong, or where almost everyone voted by mail.
       unless(pollworker_floor OR pollworker_swap OR county_pollworker_swap OR zero_pollworkers
              OR (eavs_turnout_tot > 0 AND in_person / eavs_turnout_tot < 0.02) IS TRUE
              OR (eavs_pworker_tot <= 5 AND voters_per_worker > 5000) IS TRUE, voters_per_worker) AS eavs_voters_per_pollworker
FROM checked
