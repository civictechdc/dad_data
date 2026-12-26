-- Whether a state's large offices are the large ones of its other years: 1 if they are the same, 0 if the numbers
-- could be anybody's. That finds a list in reversed order, one sorted as text, and another state's list. A section
-- averages its questions, for the ones that jump around too much alone, such as military and overseas voters.
WITH sizes AS (
  SELECT * FROM survey_unmarked_numbers WHERE number > 0 AND usual_size IS NOT NULL AND "Year" >= 2008
),
lists AS (
  SELECT question AS list, 'question' AS kind, "State_Abbr", "Year", eavs_row_id, size, usual_size FROM sizes
  UNION ALL
  SELECT section, 'section', "State_Abbr", "Year", eavs_row_id, avg(size), avg(usual_size)
  -- Voting machines have yes-or-no questions next to counts.
  FROM sizes WHERE NOT regexp_like(section, '^(scanner|bmd|dre|lever|punchcard|handcount|epb)')
  GROUP BY section, "State_Abbr", "Year", eavs_row_id HAVING count(*) >= 2
),
agreement AS (
  SELECT list, kind, "State_Abbr", "Year", count(*) AS offices, corr(size, usual_size) AS agrees
  FROM lists GROUP BY list, kind, "State_Abbr", "Year"
  HAVING count(*) >= 20 AND stddev(size) > 0 AND stddev(usual_size) > 0
),
compared AS (
  SELECT one.list, one.kind, one."State_Abbr", one."Year", one.offices, one.agrees,
    median(other.agrees) AS usually, min(other.agrees) AS lowest_other
  FROM agreement one JOIN agreement other ON other."State_Abbr" = one."State_Abbr" AND other.list = one.list
    AND other.kind = one.kind AND other."Year" <> one."Year"
  GROUP BY one.list, one.kind, one."State_Abbr", one."Year", one.offices, one.agrees HAVING count(*) >= 3
)
SELECT list, kind, "State_Abbr", "Year", offices, agrees, usually, lowest_other,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('offices_keep_their_order.', compared.list) AND answer."State_Abbr" = compared."State_Abbr"
      AND answer.years = CAST(compared."Year" AS VARCHAR)
  ) AS answered
FROM compared WHERE agrees < 0.5
