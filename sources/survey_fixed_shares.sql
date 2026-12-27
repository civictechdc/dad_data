-- Two answers of one section that keep the same share in nearly every office of a state. Counts don't do that, so one
-- of the two was worked out from the other, such as 34 percent of the registration forms for every motor vehicle office.
-- A share of 1 is a part of a list that repeats another part: each ballot or form is filed twice, and the total can hold both.
WITH numbers AS (
  SELECT "State_Abbr", "Year", eavs_row_id, question, number,
    CASE WHEN section IN ('reg', 'regtot', 'regnew', 'regdup', 'regrej') THEN 'forms'
         WHEN section IN ('trans', 'retrn', 'count', 'rej') THEN 'overseas' ELSE section END AS family
  FROM survey_unmarked_numbers
  WHERE number >= 30 AND section IN ('regist', 'reg', 'regtot', 'regnew', 'regdup', 'regrej', 'remov', 'confnotc', 'mail', 'trans', 'retrn', 'count', 'rej', 'prov', 'turnout', 'pworker')
),
asked AS (
  SELECT "State_Abbr", "Year", question FROM numbers GROUP BY "State_Abbr", "Year", question HAVING count(*) >= 6
),
pairs AS (
  SELECT part."State_Abbr", part."Year", part.eavs_row_id, part.question, whole.question AS other_question, part.number, whole.number AS other_number
  FROM numbers part
  JOIN asked one ON one."State_Abbr" = part."State_Abbr" AND one."Year" = part."Year" AND one.question = part.question
  JOIN numbers whole ON whole.eavs_row_id = part.eavs_row_id AND whole.family = part.family AND whole.question <> part.question
  WHERE part.number < whole.number
),
middle AS (
  SELECT "State_Abbr", "Year", question, other_question, median(number / other_number) AS share
  FROM pairs GROUP BY "State_Abbr", "Year", question, other_question HAVING count(*) >= 6
),
-- The share of all offices that are near the middle, because one small office can't give it exactly.
shares AS (
  SELECT pairs."State_Abbr", pairs."Year", pairs.question, pairs.other_question, sum(pairs.number) / sum(pairs.other_number) AS share
  FROM pairs JOIN middle ON middle."State_Abbr" = pairs."State_Abbr" AND middle."Year" = pairs."Year" AND middle.question = pairs.question AND middle.other_question = pairs.other_question
  WHERE middle.share < 0.97 AND abs(pairs.number / pairs.other_number - middle.share) <= 0.03 * middle.share + 1 / pairs.other_number
  GROUP BY pairs."State_Abbr", pairs."Year", pairs.question, pairs.other_question
),
fits AS (
  -- To the last unit, or a five-hundredth of a large number where the share itself was rounded.
  SELECT pairs.*, shares.share, abs(pairs.number - shares.share * pairs.other_number) <= 1.01 + pairs.number / 500 AS is_exact
  FROM pairs JOIN shares ON shares."State_Abbr" = pairs."State_Abbr" AND shares."Year" = pairs."Year" AND shares.question = pairs.question AND shares.other_question = pairs.other_question
),
found AS (
  SELECT "State_Abbr", "Year", question, other_question, max(share) AS share,
    count(CASE WHEN is_exact THEN 1 END) AS exact_offices, count(*) AS offices
  FROM fits
  GROUP BY "State_Abbr", "Year", question, other_question
  -- The same few small numbers can fit any share. Pairs that come close stay in the table, to show how far off chance is.
  HAVING count(*) >= 6 AND 2 * count(CASE WHEN is_exact THEN 1 END) >= count(*) AND count(DISTINCT CASE WHEN is_exact THEN number END) >= 5
    AND count(CASE WHEN is_exact AND other_number > number + 20 THEN 1 END) >= 5
),
twins AS (
  SELECT DISTINCT one.question, other.question AS other_question
  FROM survey_lists one JOIN survey_lists other ON other.total = one.total AND other.list = one.list AND other.question > one.question
  WHERE one.adds_up AND other.adds_up
),
repeated AS (
  SELECT one."State_Abbr", one."Year", one.question, other.question AS other_question, 1.0 AS share,
    count(CASE WHEN one.number = other.number THEN 1 END) AS exact_offices, count(*) AS offices
  FROM twins JOIN numbers one ON one.question = twins.question
  JOIN numbers other ON other.eavs_row_id = one.eavs_row_id AND other.question = twins.other_question
  WHERE EXISTS (
    SELECT 1 FROM survey_lists left_item
    JOIN survey_lists right_item ON right_item.total = left_item.total AND right_item.list = left_item.list
      AND right_item.question = twins.other_question
    WHERE left_item.question = twins.question AND left_item.adds_up AND right_item.adds_up
      AND (TRY_CAST(left_item.first_year AS BIGINT) IS NULL OR CAST(one."Year" AS BIGINT) >= TRY_CAST(left_item.first_year AS BIGINT))
      AND (TRY_CAST(left_item.last_year AS BIGINT) IS NULL OR CAST(one."Year" AS BIGINT) <= TRY_CAST(left_item.last_year AS BIGINT))
      AND (TRY_CAST(right_item.first_year AS BIGINT) IS NULL OR CAST(one."Year" AS BIGINT) >= TRY_CAST(right_item.first_year AS BIGINT))
      AND (TRY_CAST(right_item.last_year AS BIGINT) IS NULL OR CAST(one."Year" AS BIGINT) <= TRY_CAST(right_item.last_year AS BIGINT))
  )
  GROUP BY one."State_Abbr", one."Year", one.question, other.question
  HAVING count(*) >= 6 AND 2 * count(CASE WHEN one.number = other.number THEN 1 END) >= count(*) AND count(DISTINCT CASE WHEN one.number = other.number THEN one.number END) >= 5
),
every_pair AS (
  SELECT * FROM found UNION ALL SELECT * FROM repeated
)
SELECT found."State_Abbr", found."Year", found.question, found.other_question, found.share, found.exact_offices, found.offices,
  10 * found.exact_offices >= 9 * found.offices AS is_fixed,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('fixed_share.', found.question, '.', found.other_question) AND answer."State_Abbr" = found."State_Abbr"
      AND answer.years = CAST(found."Year" AS VARCHAR)
  ) AS answered
FROM every_pair found
