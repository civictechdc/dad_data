-- How many voters left each county's list, and how unusual that is. Gaps between racial groups use only the race that
-- voters gave themselves. No number here shows a group of 1 to 10 voters, or lets a reader work one out.
WITH changes AS (
  SELECT *, CAST(left(last_date, 4) AS BIGINT) AS "Year", CAST(CAST(last_date AS DATE) - CAST(first_date AS DATE) AS BIGINT) AS days,
         change LIKE '%_to_removed' OR change LIKE '%_to_dropped_from_file' AS has_left,
         (NOT is_hidden AND enough_voters(voters)) IS TRUE AS is_shown
  FROM voter_list_changes
  WHERE change <> 'new_registrant'
), groups AS (
  -- The voters on the first of two copies of a county's list, all of them and by race, and how many weren't on the last.
  -- Rows without terms are like rows with other terms.
  SELECT "Year", county_fips_2022, first_date, last_date, days, race, sum(voters) AS voters,
         min(coalesce(license, '')) AS license, max(coalesce(license, '')) AS other_license,
         coalesce(sum(voters) FILTER (WHERE has_left), 0.0) AS removed,
         bool_or(is_hidden) OR count(voters) < count(*) AS has_hidden,
         -- Anyone can read the numbers of 11 voters or more in the list of changes, of the groups that are in no gap too.
         coalesce(sum(voters) FILTER (WHERE is_shown AND has_left), 0.0) AS shown_removed, bool_or(has_left AND NOT is_shown) AS hides_removed,
         coalesce(sum(voters) FILTER (WHERE is_shown AND NOT has_left), 0.0) AS shown_stayed, bool_or(NOT has_left AND NOT is_shown) AS hides_stayed
  FROM changes
  GROUP BY "Year", county_fips_2022, first_date, last_date, days, race
), screened AS (
  SELECT *, race = 'ALL' AS is_all, race IN ('WHITE', 'BLACK', 'HISPANIC') AS is_compared,
         (NOT has_hidden AND voters > 0 AND enough_voters(removed) AND enough_voters(voters - removed)) IS TRUE AS is_enough
  FROM groups
), lists AS (
  SELECT "Year", county_fips_2022, first_date, last_date, days, CASE WHEN min(license) = max(other_license) THEN nullif(min(license), '') END AS license,
         -- Copies of two different months don't say which of them a score is from.
         count(*) OVER (PARTITION BY "Year", county_fips_2022, days) AS same_days,
         max(voters) FILTER (WHERE is_all AND is_enough) AS voters,
         max(removed) FILTER (WHERE is_all AND is_enough) AS removed,
         max(removed / voters) FILTER (WHERE race = 'WHITE') AS white,
         max(removed / voters) FILTER (WHERE race = 'BLACK') AS black,
         max(removed / voters) FILTER (WHERE race = 'HISPANIC') AS hispanic,
         count(*) FILTER (WHERE is_compared AND is_enough) = 3 AS are_compared,
         sum(shown_removed) FILTER (WHERE NOT is_all) AS shown_removed, count(*) FILTER (WHERE NOT is_all AND hides_removed) AS hidden_removed,
         sum(shown_stayed) FILTER (WHERE NOT is_all) AS shown_stayed, count(*) FILTER (WHERE NOT is_all AND hides_stayed) AS hidden_stayed
  FROM screened
  GROUP BY "Year", county_fips_2022, first_date, last_date, days
), scores AS (
  -- Only the two copies of a voter list show whether enough voters stand behind a rate that was made from them, so the rate
  -- is theirs, and they have to be as many days apart as the score says. The model's numbers are made from the upstream
  -- rate. They stay out unless voters left the list, and that rate stands for just as many.
  SELECT s.*, s.source = 'sentinel_roll_panel' AS is_from_lists, l.first_date, l.last_date, l.license, l.removed / l.voters AS list_rate,
         s.source <> 'sentinel_roll_panel' OR (l.removed > 0 AND abs(s.removal_rate * l.voters - l.removed) < 0.5) IS TRUE AS is_confirmed,
         -- A county has both gaps or neither. One gap alone would tell that the other group is small, and next to the county's
         -- rate that can be enough to find how small. Few whole numbers fit a gap, so a reader can find how many voters of each
         -- group in it left the list and how many stayed, and take them from the county's, with every other number that is
         -- shown. What is left over belongs to the groups that hide a number, and has to be enough for each of them. That a
         -- number is hidden doesn't make it a small one, as the source also hides those that would give a small one away.
         l.white, l.black, l.hispanic,
         l.are_compared AND enough_for_each(l.removed - l.shown_removed, l.hidden_removed)
           AND enough_for_each(l.voters - l.removed - l.shown_stayed, l.hidden_stayed) AS has_gaps
  FROM voter_removal_scores s
  LEFT JOIN lists l
    ON s.source = 'sentinel_roll_panel' AND l."Year" = s."Year" AND l.county_fips_2022 = s.county_fips_2022 AND l.days = s.days AND l.same_days = 1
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
       CASE WHEN has_gaps THEN (black - white) * 100.0 END AS sentinel_black_vs_white_removal_gap_pp,
       CASE WHEN has_gaps THEN (hispanic - white) * 100.0 END AS sentinel_hisp_vs_white_removal_gap_pp,
       CASE WHEN has_gaps THEN 'self_reported' END AS sentinel_race_disparity_source,
       CASE WHEN has_gaps THEN 'state_voter_file_legacy' END AS sentinel_race_taxonomy_vintage,
       -- The lists' own terms, or none where we don't have them, or have two. They are never the survey's.
       CASE WHEN is_from_lists THEN license ELSE 'EAVS_PUBLIC_DOMAIN' END AS sentinel_source_license
FROM scores
