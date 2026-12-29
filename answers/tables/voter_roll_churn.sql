-- How many voters left each county's list, and how unusual that is. Gaps between racial groups use only the race that
-- voters gave themselves. No number here shows a group of 1 to 10 voters, or lets a reader work one out.
WITH changes AS (
  SELECT *, CAST(left(last_date, 4) AS BIGINT) AS "Year", CAST(CAST(last_date AS DATE) - CAST(first_date AS DATE) AS BIGINT) AS days
  FROM voter_list_changes
  WHERE change <> 'new_registrant'
), groups AS (
  -- The voters on the first of two copies of a county's list, all of them and by race, and how many weren't on the last.
  SELECT "Year", county_fips_2022, first_date, last_date, days, race, min(license) AS license, max(license) AS other_license, sum(voters) AS voters,
         coalesce(sum(voters) FILTER (WHERE change LIKE '%_to_removed' OR change LIKE '%_to_dropped_from_file'), 0.0) AS removed,
         bool_or(is_hidden) OR count(voters) < count(*) AS has_hidden
  FROM changes
  GROUP BY "Year", county_fips_2022, first_date, last_date, days, race
), screened AS (
  SELECT *, race = 'ALL' AS is_all, race IN ('WHITE', 'BLACK', 'HISPANIC') AS is_compared,
         (NOT has_hidden AND voters > 0 AND enough_voters(removed) AND enough_voters(voters - removed)) IS TRUE AS is_enough
  FROM groups
), lists AS (
  SELECT "Year", county_fips_2022, first_date, last_date, days, CASE WHEN min(license) = max(other_license) THEN min(license) END AS license,
         -- Copies of two different months don't say which of them a score is from.
         count(*) OVER (PARTITION BY "Year", county_fips_2022, days) AS same_days,
         max(voters) FILTER (WHERE is_all AND is_enough) AS voters,
         max(removed) FILTER (WHERE is_all AND is_enough) AS removed,
         max(removed / voters) FILTER (WHERE race = 'WHITE' AND is_enough) AS white,
         max(removed / voters) FILTER (WHERE race = 'BLACK' AND is_enough) AS black,
         max(removed / voters) FILTER (WHERE race = 'HISPANIC' AND is_enough) AS hispanic,
         coalesce(sum(voters) FILTER (WHERE is_compared AND is_enough), 0.0) AS compared_voters,
         coalesce(sum(removed) FILTER (WHERE is_compared AND is_enough), 0.0) AS compared_removed,
         coalesce(sum(voters) FILTER (WHERE NOT is_all AND NOT is_compared), 0.0) AS never_compared_voters,
         -- How many groups are in no gap, if one of them is hidden. A reader can't tell which, so each may be.
         CASE WHEN bool_or(NOT is_all AND NOT is_enough) THEN count(*) FILTER (WHERE NOT is_all AND NOT (is_compared AND is_enough)) ELSE 0 END AS hidden_groups
  FROM screened
  GROUP BY "Year", county_fips_2022, first_date, last_date, days
), scores AS (
  -- Only the two copies of a voter list show whether enough voters stand behind a rate that was made from them, so the rate
  -- is theirs, and they have to be as many days apart as the score says. The model's numbers are made from the upstream
  -- rate. They stay out unless voters left the list, and that rate stands for just as many.
  SELECT s.*, s.source = 'sentinel_roll_panel' AS is_from_lists, l.first_date, l.last_date, l.license, l.removed / l.voters AS list_rate,
         s.source <> 'sentinel_roll_panel' OR (l.removed > 0 AND abs(s.removal_rate * l.voters - l.removed) < 0.5) IS TRUE AS is_confirmed,
         -- Few whole numbers fit a gap, so a reader can find how many voters of each group in it left the list and how many
         -- stayed, and take them from the county's. What is left over has to be enough voters too, and not one hidden group.
         -- A missing gap tells that its group is small. So everyone left over who left could be of a race that is never compared.
         l.white, l.black, l.hispanic,
         l.hidden_groups <> 1 AND l.removed - l.compared_removed <= l.never_compared_voters
           AND enough_left_over(l.removed - l.compared_removed, l.hidden_groups)
           AND enough_left_over(l.voters - l.compared_voters - (l.removed - l.compared_removed), l.hidden_groups) AS has_gaps
  FROM voter_removal_scores s
  LEFT JOIN lists l
    ON s.source = 'sentinel_roll_panel' AND l."Year" = s."Year" AND l.county_fips_2022 = s.county_fips_2022 AND l.days = s.days AND l.same_days = 1
), gaps AS (
  SELECT *, CASE WHEN has_gaps THEN (black - white) * 100.0 END AS black_gap, CASE WHEN has_gaps THEN (hispanic - white) * 100.0 END AS hispanic_gap
  FROM scores
)
SELECT "Year", county_fips_2022,
       CASE WHEN is_from_lists THEN list_rate ELSE removal_rate END AS voter_churn_rate,
       expected_rate AS sentinel_expected_churn_rate,
       CASE WHEN is_confirmed THEN modeled_rate END AS sentinel_eb_posterior_churn_rate,
       CASE WHEN is_confirmed THEN unusual_score END AS sentinel_churn_anomaly_z,
       CASE WHEN is_confirmed THEN reason_mix_score END AS sentinel_nmf_residual,
       CASE WHEN is_confirmed AND unusual_score IS NOT NULL THEN is_unusual END AS sentinel_churn_anomaly_flag,
       source AS sentinel_data_source_tier, eric_status AS sentinel_eric_status, days AS sentinel_interval_days,
       first_date AS sentinel_snapshot_t0_date, last_date AS sentinel_snapshot_t1_date,
       black_gap AS sentinel_black_vs_white_removal_gap_pp, hispanic_gap AS sentinel_hisp_vs_white_removal_gap_pp,
       CASE WHEN coalesce(black_gap, hispanic_gap) IS NOT NULL THEN 'self_reported' END AS sentinel_race_disparity_source,
       CASE WHEN coalesce(black_gap, hispanic_gap) IS NOT NULL THEN 'state_voter_file_legacy' END AS sentinel_race_taxonomy_vintage,
       -- The lists' own terms, or none where we don't have them, or have two. They are never the survey's.
       CASE WHEN is_from_lists THEN license ELSE 'EAVS_PUBLIC_DOMAIN' END AS sentinel_source_license
FROM gaps
