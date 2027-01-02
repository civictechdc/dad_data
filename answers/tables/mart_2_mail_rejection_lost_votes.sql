-- Mail ballots that were sent, returned, rejected, fixed or never came back.
WITH rates AS (
  SELECT "Year", "State_Abbr", county_fips_2022, bool_or(is_partial) AS rate_is_partial, bool_or(has_unsure_office) AS has_unsure_office,
         bool_or(has_any_mail_overage) IS TRUE AS has_any_mail_overage,
         bool_or(is_partial) FILTER (WHERE rate IN ('returned', 'rejected')) IS TRUE AS ret_or_rej_partial,
         max(value) FILTER (WHERE rate = 'returned') AS return_rate,
         max(whole - part) FILTER (WHERE rate = 'returned') AS unreturned,
         max(value) FILTER (WHERE rate = 'rejected') AS rejection_rate,
         max(part) FILTER (WHERE rate = 'rejected') AS rejected_part,
         max(whole) FILTER (WHERE rate = 'rejected') AS rejected_whole,
         max(value) FILTER (WHERE rate = 'cure_success') AS eavs_mail_cure_success_rate,
         max(value) FILTER (WHERE rate = 'cure_rejection') AS eavs_mail_cure_rejection_rate,
         max(value) FILTER (WHERE rate = 'cured') AS eavs_cured_share_of_returned_mail
  FROM county_rates
  WHERE topic = 'mail'
  GROUP BY "Year", "State_Abbr", county_fips_2022
), joined AS (
  SELECT c.*, r.* EXCEPT ("Year", "State_Abbr", county_fips_2022, unreturned),
         q.mail_cure_success_rate AS state_mail_cure_success_rate,
         q.mail_cure_rejection_rate AS state_mail_cure_rejection_rate,
         q.cured_share_of_returned_mail AS state_cured_share_of_returned_mail,
         q.mail_cure_share_sum_exceeds_one_flag AS state_mail_cure_share_sum_exceeds_one_flag,
         s.* EXCEPT ("Year", county_fips_2022), u.* EXCEPT ("Year", county_fips_2022), u."Year" IS NOT NULL AS usps_spm_bridged_flag,
         f.* EXCEPT ("Year", county_fips_2022), o.rto_gt50mi_res_share AS usps_rto_gt50mi_share,
         o.res_weighted_dist_to_hub_miles AS usps_rto_mean_hub_distance_miles, o.is_rto_gt50mi_majority_county AS usps_rto_majority_gt50mi_flag,
         o.imb_probe_sampling_stratum AS usps_rto_imb_probe_stratum,
         w.* EXCEPT ("Year", "State_Abbr"), e.zero_mail_rejections, e.mail_swap OR x.mail_swap IS TRUE AS mail_swap,
         -- Of the offices in the return rate. Where nobody was sent a ballot there is no rate, and none that didn't come back.
         coalesce(r.unreturned, CASE WHEN c.eavs_mail_trans_tot = 0 AND c.eavs_mail_ret = 0 AND NOT r.has_unsure_office THEN 0.0 END) AS unreturned,
         -- Rhode Island gave its 2020 counted ballots as its sent ballots, so none of its ballots count as lost.
         counted_as_sent(c."Year", c."State_Abbr", c.eavs_mail_trans_tot, c.eavs_mail_ret, c.eavs_mail_count, c.eavs_mail_rej_tot) AS counted_as_sent
  FROM county_totals c
  LEFT JOIN rates r ON r."Year" = c."Year" AND r."State_Abbr" = c."State_Abbr" AND r.county_fips_2022 = c.county_fips_2022
  LEFT JOIN state_errors e ON e."Year" = c."Year" AND e."State_Abbr" = c."State_Abbr"
  LEFT JOIN county_errors x
    ON x."Year" = c."Year" AND x."State_Abbr" = c."State_Abbr" AND x.county_fips_2022 = c.county_fips_2022
  LEFT JOIN state_survey_ratios q ON q."Year" = c."Year" AND q."State_Abbr" = c."State_Abbr"
  LEFT JOIN state_mail_ballots s ON s."Year" = c."Year" AND s.county_fips_2022 = c.county_fips_2022
  LEFT JOIN postal_service u ON u."Year" = c."Year" AND u.county_fips_2022 = c.county_fips_2022
  LEFT JOIN mail_ballot_tracking f ON f."Year" = c."Year" AND f.county_fips_2022 = c.county_fips_2022
  LEFT JOIN usps_rto_county_exposure_2026 o ON c."Year" >= 2026 AND o.county_fips_2022 = c.county_fips_2022
  LEFT JOIN law_in_force w ON w."Year" = c."Year" AND w."State_Abbr" = c."State_Abbr"
), tested AS (
  SELECT *,
         mail_swap OR impossible_mail(eavs_mail_trans_tot, eavs_mail_ret, eavs_mail_count, eavs_mail_rej_tot, eavs_turnout_mail) AS is_impossible,
         (eavs_mail_ret > eavs_mail_trans_tot) IS TRUE OR (unreturned + eavs_mail_rej_tot > eavs_mail_trans_tot) IS TRUE AS is_over_sent,
         (eavs_mail_cure_rej > eavs_mail_rej_tot) IS TRUE AS cure_rej_bad,
         (eavs_mail_rej_late > eavs_mail_rej_tot) IS TRUE
           OR (eavs_mail_rej_novotersign > eavs_mail_rej_tot) IS TRUE
           OR (eavs_mail_rej_nomatchsign > eavs_mail_rej_tot) IS TRUE
           OR (coalesce(eavs_mail_rej_late, 0.0) + coalesce(eavs_mail_rej_novotersign, 0.0) + coalesce(eavs_mail_rej_nomatchsign, 0.0) > eavs_mail_rej_tot) IS TRUE AS rej_reasons_bad,
         (state_admin_mail_accepted + state_admin_mail_rejected > state_admin_mail_returned) IS TRUE AS state_is_impossible,
         coalesce(state_admin_mail_returned, state_admin_mail_sent) AS state_whole,
         coalesce(state_admin_mail_sent, state_admin_mail_returned, state_admin_mail_accepted, state_admin_mail_rejected,
                  state_admin_mail_cured) IS NOT NULL AS has_state_admin_mail_detail,
         excluded_share > 0 OR rate_is_partial IS TRUE OR array_has_any(partly, make_array(
           'mail_trans_tot', 'mail_ret', 'mail_count', 'mail_rej_tot', 'mail_rej_late', 'mail_rej_novotersign',
           'mail_rej_nomatchsign', 'mail_cure_tot', 'mail_cure_count', 'mail_cure_rej', 'turnout_mail')) AS is_partly
  FROM joined
), lost AS (
  SELECT * REPLACE (
           unless(is_impossible, eavs_cured_share_of_returned_mail) AS eavs_cured_share_of_returned_mail,
           unless(cure_rej_bad, eavs_mail_cure_success_rate) AS eavs_mail_cure_success_rate,
           unless(cure_rej_bad, eavs_mail_cure_rejection_rate) AS eavs_mail_cure_rejection_rate),
         unless(cure_rej_bad, eavs_mail_cure_success_rate) AS eavs_mail_cure_rate,
         is_impossible OR is_over_sent OR counted_as_sent AS hide_return,
         unless(mail_swap OR zero_mail_rejections OR cure_rej_bad OR rej_reasons_bad
                OR mail_rejections_unsure("Year", "State_Abbr", eavs_mail_trans_tot, eavs_mail_ret, eavs_mail_count, eavs_mail_rej_tot, eavs_turnout_mail), rejection_rate) AS eavs_mail_rejection_rate,
         -- The rejected ballots are the whole county's, so the ones that didn't come back have to be too. An office that gave
         -- only one of the two would add to one and not to the other, so every office has to have given all three counts cleanly.
         unless(is_impossible OR is_over_sent OR counted_as_sent OR has_unsure_office OR has_any_mail_overage IS TRUE
                OR cure_rej_bad OR rej_reasons_bad
                OR ret_or_rej_partial OR unreturned IS DISTINCT FROM eavs_mail_trans_tot - eavs_mail_ret
                OR (eavs_mail_ret > 0 AND rejected_part IS DISTINCT FROM eavs_mail_rej_tot)
                OR array_has_any(partly, make_array('mail_trans_tot', 'mail_ret', 'mail_rej_tot'))
                OR (eavs_mail_count + eavs_mail_rej_tot > eavs_mail_ret) IS TRUE, unreturned + eavs_mail_rej_tot) AS lost_ballots
  FROM tested
), typical AS (
  -- What the counties have in common, to steady the rates of small ones. It is worked out here and not in
  -- `county_rates`, because only here is a rate left out when the county's mail counts contradict each other.
  SELECT "Year" AS typical_year, sum(rejected_part) / sum(rejected_whole) AS typical_rate,
         prior_weight(count(*), sum(rejected_part), sum(rejected_whole), sum(rejected_whole * rejected_whole),
                      steady(sum(rejected_part * rejected_part / rejected_whole))) AS typical_weight
  FROM lost
  WHERE eavs_mail_rejection_rate IS NOT NULL AND NOT too_few(rejected_whole)
  GROUP BY "Year"
)
SELECT * EXCEPT (state_admin_mail_source, state_admin_mail_channel),
       is_partly OR dropped_muni_voter_share > 0 AS is_partial_county_reporting,
       county_completeness(dropped_muni_voter_share, is_partly) AS county_rollup_completeness_tier,
       excluded_share AS excluded_errata_voter_share,
       unless(hide_return, return_rate) AS eavs_mail_return_rate,
       unless(eavs_mail_rejection_rate IS NULL, wilson_bound(rejected_part, rejected_whole, -1.0)) AS eavs_mail_rejection_rate_low,
       unless(eavs_mail_rejection_rate IS NULL, wilson_bound(rejected_part, rejected_whole, 1.0)) AS eavs_mail_rejection_rate_high,
       unless(eavs_mail_rejection_rate IS NULL, adjusted_rate(rejected_part, rejected_whole, typical_rate, typical_weight)) AS eavs_mail_rejection_rate_adjusted,
       unless(hide_return OR has_any_mail_overage IS TRUE OR (eavs_mail_count + eavs_mail_rej_tot > eavs_mail_ret) IS TRUE, unreturned) AS eavs_unreturned_mail_count,
       unless(hide_return, 1.0 - return_rate) AS eavs_unreturned_mail_rate,
       CASE WHEN has_state_admin_mail_detail THEN state_admin_mail_source END AS state_admin_mail_source,
       CASE WHEN has_state_admin_mail_detail THEN state_admin_mail_channel END AS state_admin_mail_channel,
       CASE WHEN has_state_admin_mail_detail THEN state_is_impossible END AS state_admin_mail_conservation_bad_flag,
       unless(state_is_impossible, proportion(state_admin_mail_rejected, state_whole)) AS state_admin_mail_rejection_rate,
       CASE WHEN NOT state_is_impossible AND state_admin_mail_cured >= 0 AND state_admin_mail_rejected >= 0
            THEN share(state_admin_mail_cured, state_admin_mail_cured + state_admin_mail_rejected) END AS state_admin_mail_cure_success_rate,
       lost_ballots AS estimated_unreturned_plus_rejected_mail,
       CASE WHEN lost_ballots IS NOT NULL
            THEN coalesce(eavs_mail_trans_tot > 0, false) OR coalesce(eavs_mail_ret > 0, false)
                 OR coalesce(eavs_mail_rej_tot > 0, false) END AS lost_votes_understate_caveat_flag
FROM lost
LEFT JOIN typical ON typical_year = "Year"
