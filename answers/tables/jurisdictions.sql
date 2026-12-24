-- Every survey row with its county in the 2020 and 2022 county versions. Its numbers are as filed,
-- except where the state's own count takes the place of the survey's, and that zero ballots from 30 or
-- more registered voters is an unanswered question, not a count.
-- `wrong_*` matches the names of the columns that can't be right: on the row itself, or when added
-- up for its county or state. Numbers on each other's rows still add up.
WITH placed AS (
  SELECT t.*, b.canonical_geo_id, b.geo_resolution, b.regist_tot_jump_flag,
         CASE WHEN b.eavs_row_id IS NULL THEN t.county_fips ELSE b.county_fips_2022 END AS county_fips_2022,
         CASE WHEN b.eavs_row_id IS NULL THEN t.county_fips ELSE b.county_fips_2020 END AS county_fips_2020
  FROM timeseries t
  LEFT JOIN eavs_geo_bridge b ON b.eavs_row_id = t.eavs_row_id
), answered AS (
  SELECT *, (turnout_tot = 0 AND regist_tot >= 30) IS TRUE AS ballots_unanswered,
         coalesce(greatest(turnout_mail, turnout_ed, turnout_ev, turnout_allmail), 0) <= 0 AS no_kinds
  FROM placed
), wrong AS (
  -- `regist_*;turnout_tot` becomes a pattern for every name that starts with regist_, and for turnout_tot.
  SELECT *, '^(' || replace(replace(columns, '*', '.*'), ';', '|') || ')$' AS names FROM corrections WHERE action = 'blank'
), official AS (
  -- The state's own count, to use in place of the survey's.
  SELECT "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name",
         max(correct_value) FILTER (WHERE columns = 'turnout_tot') AS turnout_tot,
         max(correct_value) FILTER (WHERE columns = 'mail_rej_tot') AS mail_rej_tot
  FROM corrections WHERE action = 'set' AND level = 'row' GROUP BY "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name"
), wrong_rows AS (
  SELECT "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name", string_agg(names, '|') AS names
  FROM wrong WHERE level = 'row' GROUP BY "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name"
), wrong_counties AS (
  -- A county that reports as one row has no line of its own for the total.
  SELECT "Year", canonical_geo_id AS county, string_agg(names, '|') AS names
  FROM wrong WHERE length(canonical_geo_id) = 5 GROUP BY "Year", canonical_geo_id
), wrong_states AS (
  SELECT "Year", "State_Abbr", string_agg(names, '|') AS names FROM wrong WHERE level = 'state_total' GROUP BY "Year", "State_Abbr"
)
SELECT p.* EXCEPT (no_kinds)
         REPLACE (coalesce(o.turnout_tot, unless(ballots_unanswered, p.turnout_tot)) AS turnout_tot,
                  coalesce(o.mail_rej_tot, p.mail_rej_tot) AS mail_rej_tot,
                  unless(ballots_unanswered AND no_kinds, turnout_mail) AS turnout_mail,
                  unless(ballots_unanswered AND no_kinds, turnout_ed) AS turnout_ed,
                  unless(ballots_unanswered AND no_kinds, turnout_ev) AS turnout_ev,
                  unless(ballots_unanswered AND no_kinds, turnout_allmail) AS turnout_allmail),
       r.names AS wrong_row, c.names AS wrong_county, s.names AS wrong_state
FROM answered p
LEFT JOIN wrong_rows r
  ON r."Year" IS NOT DISTINCT FROM p."Year" AND r."State_Abbr" IS NOT DISTINCT FROM p."State_Abbr"
 AND r."FIPSCode" IS NOT DISTINCT FROM p."FIPSCode" AND r."Jurisdiction_Name" IS NOT DISTINCT FROM p."Jurisdiction_Name"
LEFT JOIN official o
  ON o."Year" IS NOT DISTINCT FROM p."Year" AND o."State_Abbr" IS NOT DISTINCT FROM p."State_Abbr"
 AND o."FIPSCode" IS NOT DISTINCT FROM p."FIPSCode" AND o."Jurisdiction_Name" IS NOT DISTINCT FROM p."Jurisdiction_Name"
LEFT JOIN wrong_counties c ON c."Year" = p."Year" AND c.county = p.county_fips_2022
LEFT JOIN wrong_states s ON s."Year" = p."Year" AND s."State_Abbr" = p."State_Abbr"
