-- Ballots from voters in the military and abroad, by state and election since 2008: how many came back, and how many were rejected.
WITH offices AS (
  -- Before 2018 the survey's file with all years has no total of counted and of rejected ballots. The yearly files do.
  SELECT "Year", "State_Abbr", sent, returned, counted, rejected, CAST(NULL AS DOUBLE) AS not_needed
  FROM survey_overseas_originals
  UNION ALL
  -- From 2018 on the survey asks about federal write-in ballots apart. The totals of the years before include them, so they are added.
  SELECT s."Year", s."State_Abbr", s.trans_tot,
         s.retrn_tot + coalesce(s.fwab_rec_tot, 0),
         s.count_tot + coalesce(s.fwab_count_tot, 0),
         s.rej_tot + coalesce(greatest(s.fwab_rec_tot - s.fwab_count_tot, 0), 0),
         reported(d.fwab_rej_abscnt_tot)
  FROM state_unmarked_rows s
  LEFT JOIN timeseries_details d ON d.eavs_row_id = s.eavs_row_id
  WHERE s."Year" >= 2018
), outcomes AS (
  SELECT *, counted IS NOT NULL AND rejected IS NOT NULL AS has_outcome FROM offices
), states AS (
  SELECT "Year", "State_Abbr", count(*) AS offices, count(*) FILTER (WHERE has_outcome) AS offices_with_outcome,
         sum(sent) AS ballots_sent, sum(returned) AS ballots_returned,
         sum(counted) FILTER (WHERE has_outcome) AS ballots_counted,
         sum(rejected) FILTER (WHERE has_outcome) AS ballots_rejected,
         sum(not_needed) FILTER (WHERE has_outcome) AS rejected_not_needed,
         sum(sent) FILTER (WHERE has_outcome) / nullif(sum(sent), 0) AS outcome_coverage,
         sum(counted + rejected) FILTER (WHERE returned IS NOT NULL) / nullif(sum(returned) FILTER (WHERE has_outcome), 0) AS outcome_of_returned
  FROM outcomes
  GROUP BY "Year", "State_Abbr"
)
SELECT "Year", "State_Abbr", offices, offices_with_outcome, ballots_sent, ballots_returned, ballots_counted, ballots_rejected, rejected_not_needed, outcome_coverage,
       CASE WHEN outcome_coverage >= 0.8 THEN ballots_rejected / nullif(ballots_counted + ballots_rejected, 0) END AS rejection_rate,
       -- The ballots counted and rejected should add up to those that came back.
       outcome_of_returned NOT BETWEEN 0.75 AND 1.25 AS is_outcome_unclear
FROM states
