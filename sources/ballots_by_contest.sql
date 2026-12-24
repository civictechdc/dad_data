-- Each ranked contest is counted again here, because places publish it in different ways.
WITH RECURSIVE marked AS (
  -- In Alaska a ballot stops counting at the second blank rank in a row.
  SELECT *, CASE WHEN "State_Abbr" = 'AK' THEN regexp_replace(ranking, '(^| > )- > -.*$', '') ELSE ranking END AS marks
  FROM ballots_by_ranking
), counted AS (
  SELECT *, marks ~ '^(- > )*overvote' AS is_overvoted,
         array_remove_all(array_remove_all(string_to_array(regexp_replace(marks, '( > )?overvote.*$', ''), ' > '), '-'), '') AS people
  FROM marked
), ranked AS (
  SELECT "Year", "State_Abbr", contest, people, sum(ballots) AS ballots
  FROM counted
  WHERE ranks > 1 AND "State_Abbr" <> 'MN' AND cardinality(people) > 0
  GROUP BY "Year", "State_Abbr", contest, people
), everyone AS (
  SELECT DISTINCT "Year", "State_Abbr", contest, person
  FROM (SELECT "Year", "State_Abbr", contest, unnest(people) AS person FROM ranked) r
), rounds AS (
  SELECT DISTINCT "Year", "State_Abbr", contest, 1 AS round, make_array('') AS gone FROM ranked
  UNION ALL
  SELECT "Year", "State_Abbr", contest, round + 1, array_append(gone, last)
  FROM (
    SELECT "Year", "State_Abbr", contest, round, gone, first_value(person ORDER BY votes, person) AS last,
           count(*) AS people_left, max(votes) AS most, sum(votes) AS votes
    FROM (
      SELECT r."Year", r."State_Abbr", r.contest, r.round, r.gone, e.person, coalesce(sum(b.ballots), 0) AS votes
      FROM rounds r
      JOIN everyone e ON e."Year" = r."Year" AND e."State_Abbr" = r."State_Abbr" AND e.contest = r.contest AND NOT array_has(r.gone, e.person)
      LEFT JOIN ranked b
        ON b."Year" = r."Year" AND b."State_Abbr" = r."State_Abbr" AND b.contest = r.contest AND array_except(b.people, r.gone)[1] = e.person
      GROUP BY r."Year", r."State_Abbr", r.contest, r.round, r.gone, e.person
    ) tally
    GROUP BY "Year", "State_Abbr", contest, round, gone
  ) standing
  WHERE people_left > 2 AND (round > 1 OR most * 2 <= votes)
), ended AS (
  SELECT "Year", "State_Abbr", contest, max(round) AS rounds, last_value(gone ORDER BY round) AS gone
  FROM rounds
  GROUP BY "Year", "State_Abbr", contest
)
SELECT c."Year", c."State_Abbr", c.county_fips_2022, c.contest, c.ranks, sum(c.ballots) AS ballots,
       coalesce(sum(c.ballots) FILTER (WHERE cardinality(c.people) = 0 AND NOT c.is_overvoted), 0) AS blank_ballots,
       coalesce(sum(c.ballots) FILTER (WHERE c.is_overvoted), 0) AS overvoted_ballots,
       e.rounds,
       CASE WHEN e.rounds > 1 THEN coalesce(sum(c.ballots) FILTER (WHERE cardinality(c.people) > 0 AND cardinality(array_except(c.people, e.gone)) = 0), 0) END AS exhausted_ballots
FROM counted c
LEFT JOIN ended e ON e."Year" = c."Year" AND e."State_Abbr" = c."State_Abbr" AND e.contest = c.contest
GROUP BY c."Year", c."State_Abbr", c.county_fips_2022, c.contest, c.ranks, e.rounds, e.gone
