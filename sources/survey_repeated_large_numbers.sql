-- Offices that give nothing but the numbers of an earlier survey in a section, where these are 30 or more. One or two equal
-- numbers prove something too if they are large: `by_chance` says how many offices of the state would repeat themselves by accident.
WITH numbers AS (
  SELECT eavs_row_id, "State_Abbr", "Year", office_code, question, number,
    CASE WHEN regexp_like(question, '^(trans|retrn|count|rej|fwab|fpca|uocv)_') THEN 'overseas'
      WHEN regexp_like(question, '^reg(new|dup|rej|tot)?_') THEN 'reg' ELSE split_part(question, '_', 1) END AS section
  FROM survey_unmarked_numbers
  WHERE number >= 30
    -- Polling places, precincts, their workers, drop boxes and machines often stay as they are.
    AND NOT regexp_like(question, '^(pollplace|precinct|pworker|dropbox)|_count[12]$')
),
compared AS (
  SELECT one.eavs_row_id, other.eavs_row_id AS other_row_id, one.section, one."State_Abbr", one."Year", other."Year" AS other_year,
    count(*) AS questions, count(CASE WHEN one.number = other.number THEN 1 END) AS same_numbers,
    max(CASE WHEN one.number = other.number THEN one.number END) AS largest_number,
    -- Two honest counts within 3% of each other are the same once in every 6% of their size.
    min(1 / (1 + 0.06 * greatest(one.number, other.number))) AS chance
  FROM numbers one JOIN numbers other ON other.question = one.question AND other.office_code = one.office_code
    AND other."State_Abbr" = one."State_Abbr" AND other."Year" < one."Year"
  GROUP BY one.eavs_row_id, other.eavs_row_id, one.section, one."State_Abbr", one."Year", other."Year"
),
by_state AS (
  SELECT "State_Abbr", "Year", other_year, section, count(*) AS offices, sum(chance) AS by_chance,
    count(CASE WHEN same_numbers >= 0.8 * questions THEN 1 END) AS same_offices
  FROM compared GROUP BY "State_Abbr", "Year", other_year, section
),
-- How much rarer than chance that is, in natural logarithms.
weighed AS (
  SELECT *, CASE WHEN same_offices > by_chance THEN same_offices * ln(same_offices / by_chance) - same_offices + by_chance ELSE 0 END AS surprise
  FROM by_state WHERE same_offices > 0
)
SELECT compared.eavs_row_id, compared.other_row_id, compared.section, compared."State_Abbr", compared."Year",
  split_part(compared.eavs_row_id, '|', 4) AS office_name, compared.questions, compared.same_numbers, compared.largest_number,
  weighed.offices, weighed.same_offices, weighed.by_chance, weighed.surprise, weighed.surprise >= 4 AS filed_again,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('own_year.', compared.section) AND answer."State_Abbr" = compared."State_Abbr"
      AND answer.years = CAST(compared."Year" AS VARCHAR)
  ) AS answered
FROM compared JOIN weighed ON weighed."State_Abbr" = compared."State_Abbr" AND weighed."Year" = compared."Year"
  AND weighed.other_year = compared.other_year AND weighed.section = compared.section
WHERE compared.same_numbers >= 0.8 * compared.questions
