-- Numbers far below what their office ever gave in other years, where the total they belong to is marked as wrong
-- and is far too low as well. Both miss the same people, so the smaller number can't be shown as right next to it.
-- Where the parts of the list add up to more than the total, the total alone can be the one that is wrong.
WITH parts AS (
  SELECT total, list, question, first_year, last_year FROM survey_lists WHERE adds_up
),
low_parts AS (
  SELECT part.eavs_row_id, part."Year", part."State_Abbr", part.office_code, part.question, part.number, parts.total, parts.list
  FROM survey_unmarked_numbers part JOIN parts ON parts.question = part.question
  -- The usual size is measured against the state's middle office, so a year with few answers everywhere doesn't count.
  WHERE part.size - part.usual_size < -ln(2)
    AND (TRY_CAST(parts.first_year AS BIGINT) IS NULL OR CAST(part."Year" AS BIGINT) >= TRY_CAST(parts.first_year AS BIGINT))
    AND (TRY_CAST(parts.last_year AS BIGINT) IS NULL OR CAST(part."Year" AS BIGINT) <= TRY_CAST(parts.last_year AS BIGINT))
),
low_totals AS (
  SELECT total.eavs_row_id, total.question, filed.number
  FROM survey_usual_numbers total JOIN (SELECT DISTINCT total FROM parts) names ON names.total = total.question
  JOIN survey_numbers filed ON filed.eavs_row_id = total.eavs_row_id AND filed.question = total.question
  LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = total.eavs_row_id AND unmarked.question = total.question
  WHERE unmarked.question IS NULL AND total.size - total.usual_size < -ln(1.6)
),
low_lists AS (
  SELECT total.eavs_row_id, total.question, parts.list
  FROM low_totals total JOIN parts ON parts.total = total.question
  JOIN survey_numbers filed ON filed.eavs_row_id = total.eavs_row_id AND filed.question = parts.question
  WHERE filed.number >= 0
    AND (TRY_CAST(parts.first_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) >= TRY_CAST(parts.first_year AS BIGINT))
    AND (TRY_CAST(parts.last_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) <= TRY_CAST(parts.last_year AS BIGINT))
  GROUP BY total.eavs_row_id, total.question, parts.list, total.number HAVING sum(filed.number) <= 1.1 * total.number
),
found AS (
  SELECT part.eavs_row_id, part."Year", part."State_Abbr", part.office_code, part.question, max(part.number) AS number, string_agg(DISTINCT part.total, ' and ') AS totals
  FROM low_parts part JOIN low_lists total ON total.eavs_row_id = part.eavs_row_id AND total.question = part.total AND total.list = part.list
  GROUP BY part.eavs_row_id, part."Year", part."State_Abbr", part.office_code, part.question
),
valid_year_pairs AS (
  SELECT DISTINCT part.question, found_year."Year" AS found_year, other_year."Year" AS other_year
  FROM (SELECT DISTINCT "Year" FROM survey_unmarked_numbers) found_year
  JOIN (SELECT DISTINCT "Year" FROM survey_unmarked_numbers) other_year ON other_year."Year" <> found_year."Year"
  JOIN parts part
    ON (TRY_CAST(part.first_year AS BIGINT) IS NULL OR CAST(found_year."Year" AS BIGINT) >= TRY_CAST(part.first_year AS BIGINT))
    AND (TRY_CAST(part.last_year AS BIGINT) IS NULL OR CAST(found_year."Year" AS BIGINT) <= TRY_CAST(part.last_year AS BIGINT))
    AND (TRY_CAST(part.first_year AS BIGINT) IS NULL OR CAST(other_year."Year" AS BIGINT) >= TRY_CAST(part.first_year AS BIGINT))
    AND (TRY_CAST(part.last_year AS BIGINT) IS NULL OR CAST(other_year."Year" AS BIGINT) <= TRY_CAST(part.last_year AS BIGINT))
),
scored AS (
  SELECT found.eavs_row_id, found.question, found."Year", found."State_Abbr", found.number, found.totals,
    count(*) AS other_surveys, min(other.number) AS lowest_other, median(other.number) AS usual_number,
    -- Three other surveys that all gave at least 10 and more than twice as much.
    count(*) >= 3 AND median(other.number) >= 20 AND 3 * found.number < median(other.number) AND min(other.number) >= 10 AND 2 * found.number < min(other.number) AS is_low
  FROM found
  JOIN survey_unmarked_numbers other ON other."State_Abbr" = found."State_Abbr" AND other.office_code = found.office_code
    AND other.question = found.question AND other."Year" <> found."Year"
  JOIN valid_year_pairs valid ON valid.question = found.question
    AND valid.found_year = found."Year" AND valid.other_year = other."Year"
  GROUP BY found.eavs_row_id, found.question, found."Year", found."State_Abbr", found.number, found.totals
)
SELECT scored.*,
  code.eavs_row_id IS NOT NULL AND EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('low_parts_are_marked.', scored.question) AND answer."State_Abbr" = scored."State_Abbr"
      AND answer.years = CAST(scored."Year" AS VARCHAR) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM scored
LEFT JOIN survey_place_codes code ON code.eavs_row_id = scored.eavs_row_id
