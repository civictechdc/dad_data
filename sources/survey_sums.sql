-- Totals that don't equal their parts, where the state's differences cancel out. That happens when some
-- places have each other's number for the total or for one part: the state's sum stays right.
WITH added AS (
  SELECT total.eavs_row_id, lists.total, lists.list AS parts, total.number, sum(part.number) AS parts_added
  FROM survey_lists lists
  JOIN survey_numbers part ON part.question = lists.question
  JOIN survey_numbers total ON total.eavs_row_id = part.eavs_row_id AND total.question = lists.total
  WHERE lists.adds_up
    AND (TRY_CAST(lists.first_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) >= TRY_CAST(lists.first_year AS BIGINT))
    AND (TRY_CAST(lists.last_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) <= TRY_CAST(lists.last_year AS BIGINT))
  GROUP BY total.eavs_row_id, lists.total, lists.list, total.number
),
compared AS (
  SELECT added.*, split_part(eavs_row_id, '|', 1) AS filed_year, split_part(eavs_row_id, '|', 2) AS state_code,
    number - parts_added AS difference
  FROM added
),
states AS (
  SELECT filed_year, state_code, total, parts,
    count(*) AS offices, count(CASE WHEN difference <> 0 THEN 1 END) AS offices_off, sum(difference) AS net_difference,
    max(abs(difference)) AS largest_difference
  FROM compared
  GROUP BY filed_year, state_code, total, parts
)
SELECT compared.eavs_row_id, compared.total, compared.parts,
  CAST(compared.filed_year AS BIGINT) AS "Year", compared.state_code AS "State_Abbr",
  split_part(compared.eavs_row_id, '|', 4) AS office_name,
  compared.number, compared.parts_added, states.largest_difference,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('totals_keep_their_parts.', compared.total) AND answer."State_Abbr" = compared.state_code
      AND answer.years = compared.filed_year
  ) AS answered
FROM compared
JOIN states ON states.filed_year = compared.filed_year AND states.state_code = compared.state_code
  AND states.total = compared.total AND states.parts = compared.parts
WHERE compared.difference <> 0 AND states.offices_off >= 2 AND states.net_difference = 0
