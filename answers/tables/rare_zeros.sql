-- Offices that gave 0 where hardly any office with about as many voters did, in any state or year. An office that gave
-- a 0 in all its surveys, or only one survey, has nothing to be compared with but the others of its size.
WITH sized AS (
  -- Each step holds the offices with up to twice as many voters. Few have a million, so these are together.
  SELECT n.*, least(floor(log2(j.voters)), 20) AS step,
         -- Where everyone votes by mail, nobody has to vote on Election Day; staffed Voter Service Centers (e.g. HI, >= 300 in-person early voters) still need places and workers.
         coalesce(j.turnout_ed, 0) + coalesce(j.turnout_ev, 0) < 0.1 * coalesce(j.turnout_tot, j.voters) AS is_by_mail,
         (coalesce(j.turnout_ed, 0) = 0 AND coalesce(j.turnout_ev, 0) >= 300 AND coalesce(j.turnout_ed, 0) + coalesce(j.turnout_ev, 0) < 0.1 * coalesce(j.turnout_tot, j.voters)) AS is_vsc_allmail
  FROM usable_numbers n
  JOIN jurisdictions j ON j.eavs_row_id = n.eavs_row_id
  WHERE j.voters >= 16
), alike AS (
  SELECT question, step, count(*) AS answers, sum(CASE WHEN number = 0 THEN 1 ELSE 0 END) AS zeros
  FROM sized GROUP BY question, step
), states AS (
  SELECT question, "State_Abbr", "Year", count(*) AS offices, sum(CASE WHEN number = 0 THEN 1 ELSE 0 END) AS zeros
  FROM sized GROUP BY question, "State_Abbr", "Year"
)
SELECT z.eavs_row_id, z.question, z."Year", z."State_Abbr", z.place_id, z.place_name,
       'The office gave 0. Offices of similar size (' || CASE WHEN z.step = 20 THEN 'more than ' || with_commas(CAST(power(2, 20) AS BIGINT))
           ELSE with_commas(CAST(power(2, z.step) AS BIGINT)) || ' to ' || with_commas(CAST(power(2, z.step + 1) - 1 AS BIGINT)) END
         || ' voters) gave ' || with_commas(alike.answers) || ' answers to this question in all surveys, and only ' || CAST(alike.zeros AS VARCHAR)
         || CASE WHEN alike.zeros = 1 THEN ' is 0. ' ELSE ' are 0. ' END || 'The 0 can be a real count or stand for no answer.' AS evidence
FROM sized z
JOIN alike ON alike.question = z.question AND alike.step = z.step
JOIN states ON states.question = z.question AND states."State_Abbr" = z."State_Abbr" AND states."Year" = z."Year"
WHERE z.number = 0 AND alike.answers >= 200 AND 100 * alike.zeros <= alike.answers
  -- Where most of a state gave 0, that says something about the state and not about the office.
  AND 2 * states.zeros < states.offices
  AND NOT (z.is_by_mail AND NOT z.is_vsc_allmail AND regexp_like(z.question, '^(turnout_ed|pollplace_|pworker_)'))
  AND NOT (z.is_vsc_allmail AND z.question = 'turnout_ed')
