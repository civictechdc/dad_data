-- What elections cost each county, from a study by Mohr and others. A cost per voter is given only
-- when the study covers at least 80% of the county's voters. Where the study has the
-- same number of ballots as a wrong one in the survey, or nearly the same, its cost per ballot is wrong too, and the number says
-- nothing about how much of the county the study covers.
WITH general AS (
  SELECT "Year", county_fips_2022, sum(total_expenditure) AS total, nullif(count(total_expenditure), 0) AS offices,
         share(sum(total_expenditure) FILTER (WHERE ballots_cast > 0),
               sum(ballots_cast) FILTER (WHERE total_expenditure IS NOT NULL AND ballots_cast > 0)) AS per_ballot,
         share(sum(total_expenditure) FILTER (WHERE registered_voters > 0),
               sum(registered_voters) FILTER (WHERE total_expenditure IS NOT NULL AND registered_voters > 0)) AS per_voter,
         sum(ballots_cast) FILTER (WHERE total_expenditure IS NOT NULL AND ballots_cast > 0) AS ballots,
         sum(registered_voters) FILTER (WHERE total_expenditure IS NOT NULL AND registered_voters > 0) AS voters,
         max(cost_per_ballot) AS listed_per_ballot, max(cost_per_registered_voter) AS listed_per_voter
  FROM mohr_general_finance
  GROUP BY "Year", county_fips_2022
), listed AS (
  SELECT count(ballots_cast) = 0 AS no_ballots, count(registered_voters) = 0 AS no_voters FROM mohr_general_finance
), parts AS (
  SELECT "Year", county_fips_2022, sum(operating_total) AS operating, sum(capital_total) AS capital
  FROM mohr_mit_opcap
  GROUP BY "Year", county_fips_2022
), filed AS (
  SELECT j."Year", j.county_fips_2022, t.turnout_tot AS ballots,
         (j.turnout_tot <> t.turnout_tot OR regexp_like('turnout_tot', j.wrong_county) OR regexp_like('turnout_tot', j.wrong_row)) IS TRUE AS is_wrong
  FROM jurisdictions j
  JOIN timeseries t ON t.eavs_row_id = j.eavs_row_id
), wrong_ballots AS (
  -- The county's sum, or the wrong number of one of its offices.
  SELECT "Year", county_fips_2022, sum(ballots) AS ballots FROM filed GROUP BY "Year", county_fips_2022 HAVING bool_or(is_wrong)
  UNION
  SELECT "Year", county_fips_2022, ballots FROM filed WHERE is_wrong
), uses_wrong_ballots AS (
  SELECT DISTINCT g."Year", g.county_fips_2022
  FROM general g
  JOIN wrong_ballots w ON w."Year" = g."Year" AND w.county_fips_2022 = g.county_fips_2022
    -- For 2006 the study read another edition of the survey, whose numbers differ a little.
    AND 10 * abs(w.ballots - g.ballots) <= w.ballots
), joined AS (
  SELECT c."Year", c."State_Abbr", c.county_fips_2022, g.total, g.offices, p.operating, p.capital,
         CASE WHEN l.no_ballots THEN CASE WHEN g.offices = 1 THEN g.listed_per_ballot END ELSE g.per_ballot END AS per_ballot,
         CASE WHEN l.no_voters THEN CASE WHEN g.offices = 1 THEN g.listed_per_voter END ELSE g.per_voter END AS per_voter,
         unless(w.county_fips_2022 IS NOT NULL, share(g.ballots, c.eavs_turnout_tot)) AS ballot_cover, share(g.voters, c.eavs_regist_tot) AS voter_cover,
         e.turnout_error IS TRUE OR s.turnout_error IS TRUE OR w.county_fips_2022 IS NOT NULL AS turnout_error
  FROM county_totals c
  CROSS JOIN listed l
  LEFT JOIN general g ON g."Year" = c."Year" AND g.county_fips_2022 = c.county_fips_2022
  LEFT JOIN parts p ON p."Year" = c."Year" AND p.county_fips_2022 = c.county_fips_2022
  LEFT JOIN uses_wrong_ballots w ON w."Year" = c."Year" AND w.county_fips_2022 = c.county_fips_2022
  LEFT JOIN county_errors e ON e."Year" = c."Year" AND e."State_Abbr" = c."State_Abbr" AND e.county_fips_2022 = c.county_fips_2022
  LEFT JOIN state_errors s ON s."Year" = c."Year" AND s."State_Abbr" = c."State_Abbr"
), tested AS (
  SELECT *, CASE WHEN ballot_cover IS NOT NULL OR voter_cover IS NOT NULL
                 THEN (ballot_cover < 0.8) IS TRUE OR (voter_cover < 0.8) IS TRUE END AS is_partial,
         ((operating IS NOT NULL OR capital IS NOT NULL)
          AND abs(coalesce(operating, 0.0) + coalesce(capital, 0.0) - total) > greatest(1.0, 0.01 * abs(total))) IS TRUE AS parts_disagree
  FROM joined
)
SELECT "Year", "State_Abbr", county_fips_2022, total AS mohr_total_expenditure, offices AS mohr_reporting_jurisdiction_count,
       CASE WHEN total >= 500 AND per_ballot >= 0.25 AND per_ballot <= 500 AND is_partial IS FALSE AND NOT turnout_error THEN per_ballot END AS mohr_cost_per_ballot,
       CASE WHEN total >= 500 AND per_voter >= 0.25 AND is_partial IS FALSE THEN per_voter END AS mohr_cost_per_registered_voter,
       is_partial AS mohr_is_partial_county,
       unless(parts_disagree, operating) AS mohr_operating_total, unless(parts_disagree, capital) AS mohr_capital_total
FROM tested
