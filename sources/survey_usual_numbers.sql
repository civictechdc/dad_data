-- Each number next to the state's typical office that year, and what the same office usually has.
WITH numbers AS (
  SELECT eavs_row_id, question, number > 0 AS above_zero, ln(number + 0.5) AS size,
    split_part(eavs_row_id, '|', 1) AS filed_year, split_part(eavs_row_id, '|', 2) AS state_code,
    -- A few places have no code of their own, so their name stands in for it.
    coalesce(nullif(split_part(eavs_row_id, '|', 3), 'NA'), split_part(eavs_row_id, '|', 4)) AS office_code
  FROM survey_numbers
  WHERE number >= 0 AND split_part(eavs_row_id, '|', 5) = '1'
),
typical AS (
  SELECT question, state_code, filed_year, median(size) AS size
  FROM numbers WHERE above_zero GROUP BY question, state_code, filed_year HAVING count(*) >= 10
),
national_typical AS (
  SELECT question, filed_year, median(size) AS size
  FROM numbers WHERE above_zero GROUP BY question, filed_year HAVING count(*) >= 10
),
sized AS (
  SELECT numbers.eavs_row_id, numbers.question, numbers.above_zero, numbers.state_code, numbers.office_code,
    numbers.size - coalesce(typical.size, nat.size, 0.0) AS size,
    row_number() OVER (PARTITION BY numbers.question, numbers.state_code, numbers.office_code ORDER BY numbers.size - coalesce(typical.size, nat.size, 0.0), numbers.filed_year) AS place
  FROM numbers
  LEFT JOIN typical ON numbers.question = typical.question AND numbers.state_code = typical.state_code
    AND numbers.filed_year = typical.filed_year
  LEFT JOIN national_typical nat ON numbers.question = nat.question AND numbers.filed_year = nat.filed_year
),
years AS (
  SELECT question, state_code, office_code, array_agg(size ORDER BY place) AS sizes, count(*) AS surveys
  FROM sized GROUP BY question, state_code, office_code
),
-- The middle of the other years: the two middle places, one further on where the number itself comes before.
middle AS (
  SELECT sized.eavs_row_id, sized.question, sized.above_zero, sized.size, years.sizes, sized.place, years.surveys,
    CAST(floor(years.surveys / 2.0) AS BIGINT) AS lower_place, CAST(floor((years.surveys - 1) / 2.0) AS BIGINT) + 1 AS upper_place
  FROM years JOIN sized ON sized.question = years.question AND sized.state_code = years.state_code
    AND sized.office_code = years.office_code
)
SELECT eavs_row_id, question, size,
  CASE WHEN surveys >= 3 THEN (
    sizes[lower_place + CASE WHEN lower_place >= place THEN 1 ELSE 0 END]
    + sizes[upper_place + CASE WHEN upper_place >= place THEN 1 ELSE 0 END]
  ) / 2 END AS usual_size,
  above_zero
FROM middle
