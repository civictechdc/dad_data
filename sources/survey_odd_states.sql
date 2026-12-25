-- States whose numbers as a whole can't be that year's. Each reading counts the offices, or the zeros, that show it.
WITH numbers AS (
  SELECT * FROM survey_unmarked_numbers
),
zeros AS (
  SELECT "State_Abbr", "Year", count(*) AS numbers, count(CASE WHEN number = 0 THEN 1 END) AS zeros
  FROM numbers WHERE "Year" >= 2008 GROUP BY "State_Abbr", "Year" HAVING count(*) >= 100
),
-- Military and overseas voters appear twice: as ballots counted and as a way of voting.
overseas AS (
  SELECT one."State_Abbr", one."Year", other."Year" AS other_year, count(*) AS offices
  FROM numbers one JOIN numbers other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code
    AND other.number = one.number
  WHERE one.question = 'turnout_uocava' AND other.question = 'count_tot' AND one.number >= 10
  GROUP BY one."State_Abbr", one."Year", other."Year"
),
again AS (
  SELECT one."State_Abbr", one."Year", one.section, one.office_code
  FROM numbers one JOIN numbers other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code
    AND other.question = one.question AND other."Year" = one."Year" - 2
  -- Machines, places and precincts often stay the same.
  WHERE one.number >= 20 AND other.number >= 20
    AND one.section NOT IN ('precinct', 'pollplace', 'pworker', 'scanner', 'bmd', 'drevvpat', 'drenovvpat', 'lever', 'punchcard', 'handcount', 'epb', 'dropbox')
  GROUP BY one."State_Abbr", one."Year", one.section, one.office_code
  HAVING count(*) >= 4 AND count(*) = count(CASE WHEN one.number = other.number THEN 1 END)
),
usual AS (
  SELECT "State_Abbr", office_code, question, median(number) AS number
  FROM numbers WHERE number > 0 GROUP BY "State_Abbr", office_code, question HAVING count(*) >= 4 AND median(number) >= 2000
),
-- A new way to register starts small, so at most one year may be far below the usual number.
steady AS (
  SELECT usual."State_Abbr", usual.office_code, usual.question, usual.number
  FROM usual JOIN numbers ON numbers."State_Abbr" = usual."State_Abbr" AND numbers.office_code = usual.office_code AND numbers.question = usual.question
  WHERE numbers.number > 0
  GROUP BY usual."State_Abbr", usual.office_code, usual.question, usual.number HAVING count(CASE WHEN 20 * numbers.number < usual.number THEN 1 END) <= 1
),
readings AS (
  SELECT 'zeros_left_out' AS reading, 'all' AS list, one."State_Abbr", one."Year", one.zeros AS found,
    CAST(median(CAST(other.zeros AS DOUBLE) / other.numbers) * one.numbers AS BIGINT) AS compared_with
  FROM zeros one JOIN zeros other ON other."State_Abbr" = one."State_Abbr" AND other."Year" <> one."Year"
  GROUP BY one."State_Abbr", one."Year", one.zeros, one.numbers
  HAVING median(CAST(other.zeros AS DOUBLE) / other.numbers) >= 0.05 AND CAST(one.zeros AS DOUBLE) / one.numbers < median(CAST(other.zeros AS DOUBLE) / other.numbers) / 5
  UNION ALL
  SELECT 'overseas_voters_of_another_year', 'turnout_uocava', other."State_Abbr", other."Year", max(other.offices), max(coalesce(own.offices, 0))
  FROM overseas other LEFT JOIN overseas own ON own."State_Abbr" = other."State_Abbr" AND own."Year" = other."Year" AND own.other_year = own."Year"
  WHERE other.other_year <> other."Year" AND other.offices >= 8 AND other.offices > coalesce(own.offices, 0)
  GROUP BY other."State_Abbr", other."Year"
  UNION ALL
  SELECT 'filed_again', section, "State_Abbr", "Year", count(*), 0
  FROM again GROUP BY section, "State_Abbr", "Year" HAVING count(*) >= 3
  UNION ALL
  SELECT 'in_thousands', numbers.question, numbers."State_Abbr", numbers."Year", count(CASE WHEN 300 * numbers.number < steady.number THEN 1 END), count(*)
  FROM steady JOIN numbers ON numbers."State_Abbr" = steady."State_Abbr" AND numbers.office_code = steady.office_code AND numbers.question = steady.question
  WHERE numbers.number > 0
  GROUP BY numbers.question, numbers."State_Abbr", numbers."Year"
  HAVING count(*) >= 5 AND 5 * count(CASE WHEN 300 * numbers.number < steady.number THEN 1 END) >= 4 * count(*)
)
SELECT reading, list, "State_Abbr", "Year", found, compared_with,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('fits_its_year.', readings.reading, '.', readings.list) AND answer."State_Abbr" = readings."State_Abbr"
      AND answer.years = CAST(readings."Year" AS VARCHAR)
  ) AS answered
FROM readings
