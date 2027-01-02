-- Each question's number summed over a state's offices, next to those offices' voters, for every survey.
-- `unusual_states` reads this five times, so this is a table of its own: a CTE is worked out again at each use,
-- and its 21 million answers, five times over, took more memory than DocSpec has.
WITH office_voters AS (
  -- The voters behind each office's numbers. North Dakota has no voter registration, so its ballots count instead.
  -- They need a name of their own: next to `jurisdictions.voters`, DocSpec can't tell two columns `voters` apart.
  SELECT t.eavs_row_id, t."Year", t."State_Abbr", t.regist_tot > 0 AS has_regist,
         coalesce(j.voters, CASE WHEN t.regist_tot >= 0 THEN t.regist_tot END, CASE WHEN t.turnout_tot >= 0 THEN t.turnout_tot END) AS voters_or_ballots
  FROM timeseries t JOIN jurisdictions j ON j.eavs_row_id = t.eavs_row_id
), state_cells AS (
  -- Every question, next to the voters of the office that answered it. `jurisdictions` leaves out each 0 that stands for no answer.
  SELECT o.*, unnest(make_array({each number in timeseries: named_struct('question', '$c', 'number', j.$c)})) AS cell
  FROM office_voters o JOIN jurisdictions j ON j.eavs_row_id = o.eavs_row_id
  WHERE o.voters_or_ballots > 0
  UNION ALL
  SELECT o.*, unnest(make_array({each number in timeseries_details: named_struct('question', '$c', 'number', d.$c)}))
  FROM office_voters o JOIN timeseries_details d ON d.eavs_row_id = o.eavs_row_id
  WHERE o.voters_or_ballots > 0
)
SELECT cell['question'] AS question, c."State_Abbr", c."Year", sum(cell['number']) AS number, max(cell['number']) AS largest,
       sum(cell['number']) / sum(c.voters_or_ballots) AS share, sum(c.voters_or_ballots) AS voters, max(whole.voters) AS state_voters,
       bool_or(c.has_regist) IS TRUE AS has_regist
FROM state_cells c
JOIN (SELECT "State_Abbr", "Year", sum(voters_or_ballots) AS voters FROM office_voters WHERE voters_or_ballots > 0 GROUP BY "State_Abbr", "Year") whole
  ON whole."State_Abbr" = c."State_Abbr" AND whole."Year" = c."Year"
LEFT JOIN (SELECT DISTINCT eavs_row_id, question FROM survey_inconsistent_numbers WHERE level = 'office') marked
  ON marked.eavs_row_id = c.eavs_row_id AND marked.question = cell['question']
WHERE cell['number'] >= 0 AND marked.question IS NULL
  -- What "other" kinds and the models of a machine stand for changes from one survey to the next. How people vote changes with the law.
  AND NOT regexp_like(cell['question'], '_oth[0-9]*(_|$)|_count[123]$|^vrs_|^turnout_(ed|ev|mail|allmail)$')
GROUP BY cell['question'], c."State_Abbr", c."Year"
-- The rest says nothing about the state where the offices with a usable number have fewer than half of its voters.
HAVING 2 * sum(c.voters_or_ballots) >= max(whole.voters)
