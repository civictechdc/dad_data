-- Numbers on another office's row, however small they are. The other checks need a large difference.
-- Where nearly every office adds up, the total and the other parts say which number an office's part should
-- have. The part is on other rows where the offices that don't add up have exactly each other's numbers,
-- or where at least half of them find theirs on the next row.
WITH lists AS (
  SELECT total, list AS parts, question, coalesce(TRY_CAST(first_year AS BIGINT), 0) AS first_year, coalesce(TRY_CAST(last_year AS BIGINT), 9999) AS last_year
  FROM survey_lists WHERE adds_up
),
-- A total that is marked as wrong can't say what its parts should be.
added AS (
  SELECT total.eavs_row_id, split_part(total.eavs_row_id, '|', 1) AS "Year", split_part(total.eavs_row_id, '|', 2) AS "State_Abbr",
    lists.total, lists.parts, total.number - sum(part.number) AS missing
  FROM lists JOIN survey_numbers part ON part.question = lists.question
  JOIN survey_unmarked_numbers total ON total.eavs_row_id = part.eavs_row_id AND total.question = lists.total
  WHERE CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) BETWEEN lists.first_year AND lists.last_year
  GROUP BY total.eavs_row_id, lists.total, lists.parts, total.number
),
states AS (
  SELECT "Year", "State_Abbr", total, parts, count(CASE WHEN missing <> 0 THEN 1 END) AS offices_off
  FROM added GROUP BY "Year", "State_Abbr", total, parts
  HAVING count(CASE WHEN missing <> 0 THEN 1 END) >= 3 AND 5 * count(CASE WHEN missing = 0 THEN 1 END) >= 4 * count(*)
),
-- Every office of such a state, also one that gives no total: its row can hold a neighbor's number.
rows_of_states AS (
  SELECT states.*, offices.eavs_row_id, lists.question
  FROM states JOIN lists ON lists.total = states.total AND lists.parts = states.parts
  JOIN (SELECT DISTINCT eavs_row_id, split_part(eavs_row_id, '|', 1) AS "Year", split_part(eavs_row_id, '|', 2) AS "State_Abbr" FROM survey_numbers) offices
    ON offices."Year" = states."Year" AND offices."State_Abbr" = states."State_Abbr"
),
neighbors AS (
  SELECT rows_of_states.*, coalesce(part.number, 0) AS number,
    lag(coalesce(part.number, 0)) OVER in_order AS row_above, lead(coalesce(part.number, 0)) OVER in_order AS row_below
  FROM rows_of_states LEFT JOIN survey_numbers part ON part.eavs_row_id = rows_of_states.eavs_row_id AND part.question = rows_of_states.question
  WINDOW in_order AS (PARTITION BY rows_of_states."Year", rows_of_states."State_Abbr", rows_of_states.total, rows_of_states.parts, rows_of_states.question ORDER BY rows_of_states.eavs_row_id)
),
off AS (
  SELECT neighbors.*, neighbors.number + added.missing AS own_number
  FROM neighbors JOIN added ON added.eavs_row_id = neighbors.eavs_row_id AND added.total = neighbors.total AND added.parts = neighbors.parts
  WHERE added.missing <> 0
),
-- A single 0 or 1 fits a neighbor by chance. So three numbers above 0 must fit, or one must be off by 2.
shifted AS (
  SELECT "Year", "State_Abbr", total, parts, question,
    array_agg(number ORDER BY number) = array_agg(own_number ORDER BY own_number) AND max(abs(own_number - number)) >= 2 AS exchanged,
    greatest(count(CASE WHEN own_number > 0 AND own_number = row_above THEN 1 END),
      count(CASE WHEN own_number > 0 AND own_number = row_below THEN 1 END)) AS on_next_row
  FROM off GROUP BY "Year", "State_Abbr", total, parts, question
)
SELECT off.eavs_row_id, off.total, off.parts, off.question, CAST(off."Year" AS BIGINT) AS "Year", off."State_Abbr",
  split_part(off.eavs_row_id, '|', 4) AS office_name, off.number, off.own_number, shifted.exchanged, shifted.on_next_row, off.offices_off,
  shifted.exchanged OR (shifted.on_next_row >= 3 AND 2 * shifted.on_next_row >= off.offices_off) AS on_other_row,
  unmarked.eavs_row_id IS NULL AS marked
FROM off JOIN shifted ON shifted."Year" = off."Year" AND shifted."State_Abbr" = off."State_Abbr" AND shifted.total = off.total
  AND shifted.parts = off.parts AND shifted.question = off.question
LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = off.eavs_row_id AND unmarked.question = off.question
