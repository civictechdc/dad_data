-- Ballots from voters in the military and abroad, by state and election since 2008: how many came back, and how many were rejected.
WITH offices AS (
  -- Before 2018 the survey's file with all years has no total of counted and of rejected ballots. The yearly files do.
  SELECT "Year", "State_Abbr", sent, returned, counted, rejected, CAST(NULL AS DOUBLE) AS not_needed
  FROM survey_overseas_originals
  UNION ALL
  -- From 2018 on the survey asks about federal write-in ballots apart. The totals of the years before include them, so they are added.
  -- Only add write-in ballots when both received and counted are present, so an unpaired count never skews returns or outcomes.
  SELECT s."Year", s."State_Abbr", s.trans_tot,
         s.retrn_tot + CASE WHEN s.fwab_rec_tot IS NOT NULL AND s.fwab_count_tot IS NOT NULL THEN s.fwab_rec_tot ELSE 0 END,
         s.count_tot + CASE WHEN s.fwab_rec_tot IS NOT NULL AND s.fwab_count_tot IS NOT NULL THEN s.fwab_count_tot ELSE 0 END,
         s.rej_tot + CASE WHEN s.fwab_rec_tot IS NOT NULL AND s.fwab_count_tot IS NOT NULL THEN greatest(s.fwab_rec_tot - s.fwab_count_tot, 0) ELSE 0 END,
         CASE
           WHEN s.fwab_rec_tot IS NOT NULL AND s.fwab_count_tot IS NOT NULL THEN
             unless(
               regexp_like('fwab_rej_abscnt_tot', s.wrong_row) OR regexp_like('fwab_rej_abscnt_tot', s.wrong_state),
               reported(d.fwab_rej_abscnt_tot)
             )
         END
  FROM state_unmarked_rows s
  LEFT JOIN timeseries_details d ON d.eavs_row_id = s.eavs_row_id
  WHERE s."Year" >= 2018
), outcomes AS (
  SELECT *, counted IS NOT NULL AND rejected IS NOT NULL AS has_outcome FROM offices
), states AS (
  SELECT "Year", "State_Abbr", count(*) AS offices, count(*) FILTER (WHERE has_outcome) AS offices_with_outcome,
         sum(sent) AS overseas_ballots_sent, sum(returned) AS overseas_ballots_returned,
         sum(counted) FILTER (WHERE has_outcome) AS overseas_ballots_counted,
         sum(rejected) FILTER (WHERE has_outcome) AS overseas_ballots_rejected,
         sum(not_needed) FILTER (WHERE has_outcome) AS rejected_not_needed,
         sum(sent) FILTER (WHERE has_outcome) / nullif(sum(sent), 0) AS outcome_coverage,
         sum(returned) FILTER (WHERE has_outcome) AS returned_with_outcome,
         sum(counted + rejected) FILTER (WHERE returned IS NOT NULL) AS outcome_with_returned
  FROM outcomes
  GROUP BY "Year", "State_Abbr"
)
SELECT "Year", "State_Abbr", offices, offices_with_outcome, overseas_ballots_sent, overseas_ballots_returned,
       overseas_ballots_counted, overseas_ballots_rejected, rejected_not_needed, outcome_coverage,
       CASE WHEN outcome_coverage >= 0.8 THEN overseas_ballots_rejected / nullif(overseas_ballots_counted + overseas_ballots_rejected, 0) END AS rejection_rate,
       -- The ballots counted and rejected should add up to those that came back.
       CASE
         WHEN returned_with_outcome = 0 THEN coalesce(outcome_with_returned, 0) > 0
         ELSE outcome_with_returned / nullif(returned_with_outcome, 0) NOT BETWEEN 0.75 AND 1.25
       END AS is_outcome_unclear
FROM states
