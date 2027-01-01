-- Mail ballots sent, returned, counted and rejected in a whole state, for the states in mail_lifecycle_funnel_7state.
-- That table hides counts that could show a group of 1 to 10 ballots, so its counties don't add up to the state. Here we
-- add up the state before anything is hidden, and leave a total out where it would give a hidden count away.
WITH whole_states AS (
  SELECT "State_Abbr", "Year", election_id, mail_channel, max(state_mailed) AS mailed, max(state_returned) AS returned,
         max(state_counted) AS counted, max(state_rejected) AS rejected
  FROM mail_ballots_by_status
  GROUP BY "State_Abbr", "Year", election_id, mail_channel
  UNION ALL
  SELECT 'NC', "Year", concat("Year", '_general'), mail_channel, sum(ballots_sent), sum(ballots_returned), sum(ballots_accepted), sum(ballots_rejected_total)
  FROM north_carolina_mail_ballots
  GROUP BY "Year", mail_channel
), shown AS (
  SELECT "State_Abbr", "Year", election_id, min(election_date) AS election_date, mail_channel, min(issuance_regime) AS issuance_regime,
         min(source_dataset_id) AS source_dataset_id, count(*) AS counties, bool_and(funnel_identity_ok) AS counts_fit,
         count(*) - count(stage_3_mailed + stage_4_returned + stage_7_counted + stage_8_rejected_total) AS counties_with_blanks,
         count(*) - count(stage_3_mailed) AS no_mailed, count(*) - count(stage_4_returned) AS no_returned,
         count(*) - count(stage_7_counted) AS no_counted, count(*) - count(stage_8_rejected_total) AS no_rejected,
         coalesce(sum(stage_3_mailed), 0) AS mailed, coalesce(sum(stage_4_returned), 0) AS returned,
         coalesce(sum(stage_7_counted), 0) AS counted, coalesce(sum(stage_8_rejected_total), 0) AS rejected,
         coalesce(sum(stage_3_mailed - stage_4_returned), 0) AS not_back, coalesce(sum(stage_4_returned - stage_7_counted), 0) AS not_counted,
         coalesce(sum(stage_4_returned - stage_7_counted - stage_8_rejected_total), 0) AS unexplained
  FROM mail_lifecycle_funnel_7state
  GROUP BY "State_Abbr", "Year", election_id, mail_channel
  -- Nevada's rows are one county.
  HAVING count(DISTINCT county_fips_2022) > 1
), checked AS (
  -- A reader can take the counties that we show from the state's total. What is left is the hidden counties together.
  -- It must not be a single county, or a group of 1 to 10 ballots. The same goes for the differences between the counts.
  SELECT s.*, w.mailed AS all_mailed, w.returned AS all_returned, w.counted AS all_counted, w.rejected AS all_rejected,
         no_mailed <> 1 AND enough_voters(w.mailed - s.mailed) AND enough_voters(w.mailed - w.returned - s.not_back) AS mailed_is_safe,
         no_returned <> 1 AND no_counted <> 1 AND no_rejected <> 1
           AND enough_voters(w.returned - s.returned) AND enough_voters(w.counted - s.counted) AND enough_voters(w.rejected - s.rejected)
           AND enough_voters(w.returned - w.counted - s.not_counted) AND enough_voters(w.returned - w.counted - w.rejected - s.unexplained)
           AND (no_mailed > 0 OR enough_voters(w.mailed - w.returned - s.not_back)) AS outcome_is_safe
  FROM shown s
  LEFT JOIN whole_states w ON w."State_Abbr" = s."State_Abbr" AND w."Year" = s."Year" AND w.election_id = s.election_id AND w.mail_channel = s.mail_channel
), totals AS (
  SELECT "State_Abbr", "Year", election_id, election_date, mail_channel, issuance_regime, source_dataset_id, counties, counties_with_blanks, counts_fit,
         CASE WHEN no_mailed = 0 THEN mailed WHEN mailed_is_safe THEN all_mailed END AS ballots_sent,
         CASE WHEN no_returned = 0 THEN returned WHEN outcome_is_safe THEN all_returned END AS ballots_returned,
         CASE WHEN no_counted = 0 THEN counted WHEN outcome_is_safe THEN all_counted END AS ballots_counted,
         CASE WHEN no_rejected = 0 THEN rejected WHEN outcome_is_safe THEN all_rejected END AS ballots_rejected
  FROM checked
)
SELECT *, CASE WHEN counts_fit THEN round(share(ballots_returned, ballots_sent), 6) END AS return_rate,
       CASE WHEN counts_fit THEN round(share(ballots_rejected, ballots_returned), 6) END AS rejection_rate
FROM totals
