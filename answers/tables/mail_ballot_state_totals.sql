-- Mail ballots sent, returned, counted and rejected in a whole state, for the states in mail_lifecycle_funnel_7state.
-- That table hides counts that could show a group of 1 to 10 ballots, so its counties don't add up to the state. Here we
-- add up the state before anything is hidden, and leave totals out where county counts conflict or where subtracting
-- visible counties could reveal or bound a hidden count below 11 ballots of residual slack.
WITH whole_states AS (
  SELECT "State_Abbr", "Year", election_id, mail_channel,
         max(state_mailed) AS mailed, max(state_returned) AS returned,
         max(state_counted) AS counted, max(state_rejected) AS rejected,
         bool_and(coalesce(state_counts_fit, true)) AS raw_counts_fit
  FROM mail_ballots_by_status
  GROUP BY "State_Abbr", "Year", election_id, mail_channel
  UNION ALL
  -- Fail closed on any upstream NULL so a missing county row never produces an understated state sum.
  SELECT 'NC', "Year", concat("Year", '_general'), mail_channel,
         CASE WHEN count(*) = count(ballots_sent) THEN sum(ballots_sent) END,
         CASE WHEN count(*) = count(ballots_returned) THEN sum(ballots_returned) END,
         CASE WHEN count(*) = count(ballots_accepted) THEN sum(ballots_accepted) END,
         CASE WHEN count(*) = count(ballots_rejected_total) THEN sum(ballots_rejected_total) END,
         bool_and(
           (ballots_returned > ballots_sent
            OR ballots_accepted > ballots_returned
            OR ballots_rejected_total > ballots_returned
            OR ballots_accepted + ballots_rejected_total > ballots_returned
            OR ballots_sent < 0 OR ballots_returned < 0 OR ballots_accepted < 0 OR ballots_rejected_total < 0) IS NOT TRUE
         ) AS raw_counts_fit
  FROM north_carolina_mail_ballots
  GROUP BY "Year", mail_channel
), shown AS (
  -- Partition counties by (stage_3_mailed IS NULL, stage_4_returned IS NULL) into:
  -- A (both shown), B (mailed shown, returned hidden), C (mailed hidden, returned shown), D (both hidden).
  SELECT "State_Abbr", "Year", election_id, min(election_date) AS election_date, mail_channel, min(issuance_regime) AS issuance_regime,
         -- All-NULL suppressed rows carry funnel_identity_ok = false; rely on raw_counts_fit for those
         -- pre-suppression counts so suppressed counties do not wipe out verified state totals.
         min(source_dataset_id) AS source_dataset_id, count(*) AS counties,
         bool_and(funnel_identity_ok OR (
           stage_1_requested IS NULL AND stage_2_issued IS NULL AND stage_3_mailed IS NULL
           AND stage_4_returned IS NULL AND stage_5_flagged_defect IS NULL AND stage_6a_cured_accepted IS NULL
           AND stage_7_counted IS NULL AND stage_8_rejected_total IS NULL
           AND arrival_share_by_t7 IS NULL AND arrival_share_by_t3 IS NULL AND arrival_share_by_t1 IS NULL
           AND arrival_share_by_t0 IS NULL AND arrival_share_post_t0 IS NULL
         )) AS shown_counts_fit,
         count(*) - count(stage_3_mailed + stage_4_returned + stage_7_counted + stage_8_rejected_total) AS counties_with_blanks,
         count(*) - count(stage_3_mailed) AS no_mailed, count(*) - count(stage_4_returned) AS no_returned,
         count(*) - count(stage_7_counted) AS no_counted, count(*) - count(stage_8_rejected_total) AS no_rejected,
         count(*) - count(stage_3_mailed - stage_4_returned) AS no_not_back,
         count(*) - count(stage_4_returned - stage_7_counted) AS no_not_counted,
         count(*) - count(stage_4_returned - stage_7_counted - stage_8_rejected_total) AS no_unexplained,
         count(CASE WHEN stage_3_mailed IS NOT NULL AND stage_4_returned IS NULL THEN 1 END) AS n_b,
         coalesce(sum(CASE WHEN stage_3_mailed IS NOT NULL AND stage_4_returned IS NULL THEN stage_3_mailed END), 0) AS mailed_b,
         coalesce(sum(CASE WHEN stage_3_mailed IS NOT NULL AND stage_4_returned IS NULL THEN coalesce(stage_6b_substituted_in_person, 0) END), 0) AS sub_b,
         coalesce(sum(CASE WHEN stage_3_mailed IS NULL OR stage_4_returned IS NULL THEN coalesce(stage_6b_substituted_in_person, 0) END), 0) AS sub_not_back,
         coalesce(sum(CASE WHEN stage_3_mailed IS NULL THEN greatest(coalesce(stage_4_returned, 0), coalesce(stage_7_counted, 0) + coalesce(stage_8_rejected_total, 0), coalesce(stage_6a_cured_accepted, 0) + coalesce(stage_8_rejected_total, 0)) + coalesce(stage_6b_substituted_in_person, 0) END), 0) AS mailed_hidden_floor,
         count(CASE WHEN stage_3_mailed IS NULL AND stage_4_returned IS NULL THEN 1 END) AS n_d,
         coalesce(sum(CASE WHEN stage_7_counted IS NULL THEN stage_6a_cured_accepted END), 0) AS cured_in_hidden_c,
         count(CASE WHEN stage_8_rejected_total IS NULL AND stage_5_flagged_defect IS NOT NULL THEN 1 END) AS flagged_without_rejected,
         count(CASE WHEN (stage_3_mailed IS NOT NULL AND (stage_4_returned IS NULL OR stage_7_counted IS NULL OR stage_8_rejected_total IS NULL) AND stage_3_mailed - coalesce(stage_6b_substituted_in_person, 0) - greatest(coalesce(stage_7_counted, 0), coalesce(stage_6a_cured_accepted, 0)) - coalesce(stage_8_rejected_total, 0) < 11) OR (stage_4_returned IS NOT NULL AND (stage_7_counted IS NULL OR stage_8_rejected_total IS NULL) AND stage_4_returned - greatest(coalesce(stage_7_counted, 0), coalesce(stage_6a_cured_accepted, 0)) - coalesce(stage_8_rejected_total, 0) < 11) THEN 1 END) AS tight_mailed_hidden_outcome,
         coalesce(sum(stage_3_mailed), 0) AS mailed, coalesce(sum(stage_4_returned), 0) AS returned,
         coalesce(sum(stage_7_counted), 0) AS counted, coalesce(sum(stage_8_rejected_total), 0) AS rejected,
         coalesce(sum(stage_3_mailed - stage_4_returned), 0) AS not_back,
         coalesce(sum(stage_4_returned - stage_7_counted), 0) AS not_counted,
         coalesce(sum(stage_4_returned - stage_7_counted - stage_8_rejected_total), 0) AS unexplained
  FROM mail_lifecycle_funnel_7state
  GROUP BY "State_Abbr", "Year", election_id, mail_channel
  -- Nevada's rows are one county.
  HAVING count(DISTINCT county_fips_2022) > 1
), checked AS (
  -- Subtracting visible counties from a state total leaves the hidden counties together. Every hidden residual must span
  -- at least 2 counties with R - (|S| - 1) >= 11 (enough_left_over), never allowing 0 to unmask hidden pairs (M_B - R_B,
  -- M_C - R_C, not_back) or stages. Zero unexplained residual is allowed only when returned, counted and rejected are all
  -- hidden in the exact same >= 2 counties (exact accounting identity r_i = c_i + j_i).
  SELECT s.*, w.mailed AS all_mailed, w.returned AS all_returned, w.counted AS all_counted, w.rejected AS all_rejected,
         s.shown_counts_fit
           AND coalesce(w.raw_counts_fit, true)
           AND (w.returned > w.mailed
                OR w.counted > w.returned
                OR w.rejected > w.returned
                OR w.counted + w.rejected > w.returned
                OR w.mailed < 0 OR w.returned < 0 OR w.counted < 0 OR w.rejected < 0) IS NOT TRUE AS counts_fit,
         no_mailed >= 2
           AND enough_left_over(w.mailed - s.mailed, no_mailed)
           AND enough_left_over(w.mailed - s.mailed - s.mailed_hidden_floor, no_mailed) AS mailed_alone_safe,
         flagged_without_rejected = 0
           AND tight_mailed_hidden_outcome = 0
           AND (no_returned = 0 OR (no_returned >= 2 AND enough_left_over(w.returned - s.returned, no_returned)))
           AND (no_counted = 0 OR (no_counted >= 2 AND enough_left_over(w.counted - s.counted, no_counted)
                                   AND enough_left_over(w.counted - s.counted - s.cured_in_hidden_c, no_counted)))
           AND (no_rejected = 0 OR (no_rejected >= 2 AND enough_left_over(w.rejected - s.rejected, no_rejected)))
           AND (no_not_counted = 0 OR (no_not_counted >= 2 AND enough_left_over(w.returned - w.counted - s.not_counted, no_not_counted)))
           AND (no_unexplained = 0
                OR (no_unexplained >= 2
                    AND (enough_left_over(w.returned - w.counted - w.rejected - s.unexplained, no_unexplained)
                         OR (w.returned - w.counted - w.rejected - s.unexplained = 0
                             AND no_returned = no_unexplained AND no_counted = no_unexplained AND no_rejected = no_unexplained))))
           AND (n_d > 0 OR n_b = 0 OR (n_b >= 2 AND enough_left_over(s.mailed_b - s.sub_b - (w.returned - s.returned), n_b))) AS outcome_is_safe,
         no_not_back = 0 OR (no_not_back >= 2 AND enough_left_over(w.mailed - w.returned - s.not_back - s.sub_not_back, no_not_back)) AS not_back_safe
  FROM shown s
  LEFT JOIN whole_states w ON w."State_Abbr" = s."State_Abbr" AND w."Year" = s."Year" AND w.election_id = s.election_id AND w.mail_channel = s.mail_channel
), totals AS (
  -- Rule 3: when counts conflict (counts_fit is false), leave out all state totals and rates.
  -- When both sent and returned would publish, require not_back_safe across all B U C U D counties.
  SELECT "State_Abbr", "Year", election_id, election_date, mail_channel, issuance_regime, source_dataset_id, counties, counties_with_blanks, counts_fit,
         CASE WHEN counts_fit THEN
           CASE WHEN no_mailed = 0 THEN mailed
                WHEN mailed_alone_safe AND (NOT (no_returned = 0 OR outcome_is_safe) OR not_back_safe) THEN all_mailed END
         END AS ballots_sent,
         CASE WHEN counts_fit THEN
           CASE WHEN no_returned = 0 THEN returned WHEN outcome_is_safe THEN all_returned END
         END AS ballots_returned,
         CASE WHEN counts_fit THEN
           CASE WHEN no_counted = 0 THEN counted WHEN outcome_is_safe THEN all_counted END
         END AS ballots_counted,
         CASE WHEN counts_fit THEN
           CASE WHEN no_rejected = 0 THEN rejected WHEN outcome_is_safe THEN all_rejected END
         END AS ballots_rejected
  FROM checked
)
SELECT *, CASE WHEN counts_fit THEN round(share(ballots_returned, ballots_sent), 6) END AS return_rate,
       CASE WHEN counts_fit THEN round(share(ballots_rejected, ballots_returned), 6) END AS rejection_rate
FROM totals
