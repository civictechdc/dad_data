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
-- Hawaii, Delaware, Alaska and the like never have ten offices, so their numbers are measured against the whole country.
-- In every other state, fewer than ten answers mean a question that hardly any office answered that year. Then there is nothing to compare with.
small_states AS (
  SELECT state_code FROM numbers GROUP BY state_code HAVING count(DISTINCT office_code) < 10
),
national_typical AS (
  SELECT question, filed_year, median(size) AS size
  FROM numbers WHERE above_zero GROUP BY question, filed_year HAVING count(*) >= 10
),
middle AS (
  SELECT question, state_code, filed_year, size FROM typical
  UNION ALL
  SELECT nation.question, small_states.state_code, nation.filed_year, nation.size FROM national_typical nation CROSS JOIN small_states
),
sized AS (
  SELECT numbers.eavs_row_id, numbers.question, numbers.above_zero, numbers.state_code, numbers.office_code,
    numbers.size - middle.size AS size,
    CAST(row_number() OVER (PARTITION BY numbers.question, numbers.state_code, numbers.office_code ORDER BY numbers.size - middle.size, numbers.filed_year) AS BIGINT) AS place,
    CAST(count(*) OVER (PARTITION BY numbers.question, numbers.state_code, numbers.office_code) AS BIGINT) AS surveys
  FROM middle
  JOIN numbers ON numbers.question = middle.question AND numbers.state_code = middle.state_code AND numbers.filed_year = middle.filed_year
),
-- The middle of the other years: the two middle places, one further on where the number itself comes before.
indexed AS (
  SELECT eavs_row_id, question, above_zero, state_code, office_code, size, place, surveys,
    CAST(floor(surveys / 2.0) AS BIGINT) AS lo,
    CAST(floor((surveys - 1) / 2.0) AS BIGINT) + 1 AS hi
  FROM sized
),
bounds AS (
  SELECT eavs_row_id, question, above_zero, size, place, surveys, lo, hi,
    max(CASE WHEN place = lo THEN size END) OVER (PARTITION BY question, state_code, office_code) AS v_lo,
    max(CASE WHEN place = lo + 1 THEN size END) OVER (PARTITION BY question, state_code, office_code) AS v_lo1,
    max(CASE WHEN place = hi THEN size END) OVER (PARTITION BY question, state_code, office_code) AS v_hi,
    max(CASE WHEN place = hi + 1 THEN size END) OVER (PARTITION BY question, state_code, office_code) AS v_hi1
  FROM indexed
)
SELECT eavs_row_id, question, size,
  CASE WHEN surveys >= 3 THEN (
    (CASE WHEN lo >= place THEN v_lo1 ELSE v_lo END)
    + (CASE WHEN hi >= place THEN v_hi1 ELSE v_hi END)
  ) / 2.0 END AS usual_size,
  above_zero
FROM bounds
