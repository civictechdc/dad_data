-- Offices that gave 0 between two surveys in which they gave 20 or more, while the state's other offices didn't have a 0,
-- or while far more of them had one than in those two surveys. Some offices write 0 where they have no answer.
WITH zeros AS (
  SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, place_name, number, turnout_allmail,
         lag("Year") OVER surveys AS year_before, lag(number) OVER surveys AS before,
         lag("Year", 2) OVER surveys AS year_long_before, lag(number, 2) OVER surveys AS long_before,
         lead("Year") OVER surveys AS year_after, lead(number) OVER surveys AS after
  FROM usable_numbers
  WINDOW surveys AS (PARTITION BY question, "State_Abbr", office_code ORDER BY "Year")
), shares AS (
  SELECT question, "State_Abbr", "Year", count(*) AS offices, sum(CASE WHEN number = 0 THEN 1 ELSE 0 END) AS with_zero,
         1.0 * sum(CASE WHEN number = 0 THEN 1 ELSE 0 END) / count(*) AS share
  FROM usable_numbers GROUP BY question, "State_Abbr", "Year"
), between_numbers AS (
  -- After the last survey nothing follows, so there the last two count. Before the first one, a state may not have had the thing yet.
  SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, place_name,
         CASE WHEN after IS NULL THEN year_long_before ELSE year_before END AS first_year, CASE WHEN after IS NULL THEN long_before ELSE before END AS first_number,
         CASE WHEN after IS NULL THEN year_before ELSE year_after END AS second_year, CASE WHEN after IS NULL THEN before ELSE after END AS second_number
  FROM zeros
  -- An election by mail alone has no voters on Election Day, and some offices give its voters under a question of their own.
  WHERE number = 0 AND before >= 20 AND question <> 'turnout_ed' AND NOT (question = 'turnout_mail' AND coalesce(turnout_allmail, 0) > 0)
)
SELECT z.*,
       'The office gave 0, but ' || with_commas(z.first_number) || ' in ' || CAST(z.first_year AS VARCHAR) || ' and ' || with_commas(z.second_number) || ' in '
         || CAST(z.second_year AS VARCHAR) || '. '
         -- Where no other office gave a number, as in D.C. and the territories, there is no state to compare with.
         || CASE WHEN now.offices = 1 THEN ''
              ELSE 'In its state, ' || CAST(now.with_zero AS VARCHAR) || ' of ' || CAST(now.offices AS VARCHAR) || ' offices gave 0 in ' || CAST(z."Year" AS VARCHAR)
                || CASE WHEN now.share < 0.1 THEN '. '
                     ELSE ', ' || CAST(one.with_zero AS VARCHAR) || ' of ' || CAST(one.offices AS VARCHAR) || ' in ' || CAST(z.first_year AS VARCHAR)
                       || ' and ' || CAST(two.with_zero AS VARCHAR) || ' of ' || CAST(two.offices AS VARCHAR) || ' in ' || CAST(z.second_year AS VARCHAR) || '. ' END END
         || 'The 0 can be a real count or stand for no answer.' AS evidence
FROM between_numbers z
JOIN shares now ON now.question = z.question AND now."State_Abbr" = z."State_Abbr" AND now."Year" = z."Year"
JOIN shares one ON one.question = z.question AND one."State_Abbr" = z."State_Abbr" AND one."Year" = z.first_year
JOIN shares two ON two.question = z.question AND two."State_Abbr" = z."State_Abbr" AND two."Year" = z.second_year
WHERE z.first_number >= 20 AND z.second_number >= 20
  AND ((now.offices >= 10 AND (now.share < 0.1 OR now.share - greatest(one.share, two.share) >= 0.3))
    OR (now.offices < 10 AND now.with_zero = 1 AND one.with_zero = 0 AND two.with_zero = 0))
