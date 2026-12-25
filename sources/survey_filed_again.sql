-- Questions that a state answered with the numbers of an earlier survey, office by office.
WITH numbers AS (
  SELECT question, "Year", "State_Abbr", office_code, number
  FROM survey_unmarked_numbers
  WHERE number >= 20
    -- Polling places, precincts, their workers, drop boxes and machines often stay as they are.
    AND NOT regexp_like(question, '^(pollplace|precinct|pworker|dropbox)|_count[12]$')
),
pairs AS (
  SELECT one.question, one."State_Abbr", one."Year", other."Year" AS other_year, one.number, other.number AS other_number
  FROM numbers one JOIN numbers other ON other.question = one.question AND other."State_Abbr" = one."State_Abbr"
    AND other.office_code = one.office_code AND other."Year" < one."Year"
),
found AS (
  SELECT question, "State_Abbr", "Year", other_year, count(*) AS offices, sum(number) AS number, sum(other_number) AS other_number,
    count(CASE WHEN number = other_number THEN 1 END) AS same_numbers,
    -- Two honest counts within 3% of each other are the same once in every 6% of their size.
    sum(CASE WHEN abs(number - other_number) <= 0.03 * other_number THEN 1 / (1 + 0.06 * other_number) ELSE 0 END) AS same_by_chance,
    CAST(count(CASE WHEN abs(number - other_number) <= 0.03 * other_number THEN 1 END) AS DOUBLE) / count(*) AS share_close
  FROM pairs GROUP BY question, "State_Abbr", "Year", other_year
)
SELECT question, "State_Abbr", "Year", other_year, offices, number, other_number, same_numbers, same_by_chance, share_close,
  same_numbers >= 3 AND same_numbers >= 0.05 * offices AND same_numbers >= 2 * same_by_chance AND share_close >= 0.5 AS filed_again,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('own_year.', found.question) AND answer."State_Abbr" = found."State_Abbr"
      AND answer.years = CAST(found."Year" AS VARCHAR)
  ) AS answered
FROM found WHERE offices >= 20 AND share_close >= 0.3
