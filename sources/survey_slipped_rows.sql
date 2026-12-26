-- Runs of offices whose numbers fit the offices a few rows up or down much better than their own.
-- An office gains when the number a few rows away is closer to what it usually has than its own number
-- is. The best run is the largest sum of gains between two rows of the list. `up_2` is two rows up.
WITH misses AS (
  SELECT eavs_row_id, question, size, usual_size, abs(size - usual_size) AS miss,
    split_part(eavs_row_id, '|', 1) AS filed_year, split_part(eavs_row_id, '|', 2) AS state_code
  FROM survey_usual_numbers
),
-- How far an office usually is from its other years: a question that jumps around proves less.
spread_ever AS (
  SELECT question, state_code, greatest(median(miss), 0.08) AS spread FROM misses GROUP BY question, state_code
),
spread_now AS (
  SELECT question, state_code, filed_year, median(miss) * 0.7 AS spread FROM misses GROUP BY question, state_code, filed_year
),
spreads AS (
  SELECT now.question, now.state_code, now.filed_year, greatest(ever.spread, coalesce(now.spread, 0)) AS spread
  FROM spread_ever ever JOIN spread_now now ON now.question = ever.question AND now.state_code = ever.state_code
  WHERE ever.spread IS NOT NULL
),
offices AS (
  SELECT eavs_row_id, split_part(eavs_row_id, '|', 1) AS filed_year, split_part(eavs_row_id, '|', 2) AS state_code,
    split_part(eavs_row_id, '|', 3) AS office_code, split_part(eavs_row_id, '|', 4) AS office_name
  FROM survey_place_codes WHERE split_part(eavs_row_id, '|', 5) = '1'
),
lists AS (
  SELECT 'name' AS sorted_by, eavs_row_id,
    row_number() OVER (PARTITION BY filed_year, state_code ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code) AS line
  FROM offices
  UNION ALL
  SELECT 'code', eavs_row_id, row_number() OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name)
  FROM offices
),
placed AS (
  SELECT lists.sorted_by, lists.line, misses.question, misses.state_code, misses.filed_year, misses.eavs_row_id, misses.size, misses.usual_size
  FROM lists JOIN misses ON misses.eavs_row_id = lists.eavs_row_id
),
listed AS (
  SELECT placed.sorted_by, placed.line, placed.question, placed.state_code, placed.filed_year,
    placed.size / spreads.spread AS size, placed.usual_size / spreads.spread AS usual_size
  FROM spreads JOIN placed ON placed.question = spreads.question AND placed.state_code = spreads.state_code
    AND placed.filed_year = spreads.filed_year
),
neighbors AS (
  SELECT *,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 6 PRECEDING AND 6 PRECEDING) AS up_6,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 5 PRECEDING AND 5 PRECEDING) AS up_5,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 4 PRECEDING AND 4 PRECEDING) AS up_4,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 3 PRECEDING AND 3 PRECEDING) AS up_3,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 2 PRECEDING AND 2 PRECEDING) AS up_2,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 1 PRECEDING AND 1 PRECEDING) AS up_1,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 1 FOLLOWING AND 1 FOLLOWING) AS down_1,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 2 FOLLOWING AND 2 FOLLOWING) AS down_2,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 3 FOLLOWING AND 3 FOLLOWING) AS down_3,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 4 FOLLOWING AND 4 FOLLOWING) AS down_4,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 5 FOLLOWING AND 5 FOLLOWING) AS down_5,
    first_value(size) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line RANGE BETWEEN 6 FOLLOWING AND 6 FOLLOWING) AS down_6
  FROM listed
),
-- One office gains at most 6, and nothing where a number is missing or both are the same. Every line
-- costs a little, so that a run ends where it stops fitting.
gains AS (
  SELECT sorted_by, question, state_code, filed_year, line,
    coalesce(CASE WHEN up_6 <> size THEN least(abs(size - usual_size), 6) - least(abs(up_6 - usual_size), 6) END, 0) - 0.1 AS up_6,
    coalesce(CASE WHEN up_5 <> size THEN least(abs(size - usual_size), 6) - least(abs(up_5 - usual_size), 6) END, 0) - 0.1 AS up_5,
    coalesce(CASE WHEN up_4 <> size THEN least(abs(size - usual_size), 6) - least(abs(up_4 - usual_size), 6) END, 0) - 0.1 AS up_4,
    coalesce(CASE WHEN up_3 <> size THEN least(abs(size - usual_size), 6) - least(abs(up_3 - usual_size), 6) END, 0) - 0.1 AS up_3,
    coalesce(CASE WHEN up_2 <> size THEN least(abs(size - usual_size), 6) - least(abs(up_2 - usual_size), 6) END, 0) - 0.1 AS up_2,
    coalesce(CASE WHEN up_1 <> size THEN least(abs(size - usual_size), 6) - least(abs(up_1 - usual_size), 6) END, 0) - 0.1 AS up_1,
    coalesce(CASE WHEN down_1 <> size THEN least(abs(size - usual_size), 6) - least(abs(down_1 - usual_size), 6) END, 0) - 0.1 AS down_1,
    coalesce(CASE WHEN down_2 <> size THEN least(abs(size - usual_size), 6) - least(abs(down_2 - usual_size), 6) END, 0) - 0.1 AS down_2,
    coalesce(CASE WHEN down_3 <> size THEN least(abs(size - usual_size), 6) - least(abs(down_3 - usual_size), 6) END, 0) - 0.1 AS down_3,
    coalesce(CASE WHEN down_4 <> size THEN least(abs(size - usual_size), 6) - least(abs(down_4 - usual_size), 6) END, 0) - 0.1 AS down_4,
    coalesce(CASE WHEN down_5 <> size THEN least(abs(size - usual_size), 6) - least(abs(down_5 - usual_size), 6) END, 0) - 0.1 AS down_5,
    coalesce(CASE WHEN down_6 <> size THEN least(abs(size - usual_size), 6) - least(abs(down_6 - usual_size), 6) END, 0) - 0.1 AS down_6
  FROM neighbors
),
running AS (
  SELECT sorted_by, question, state_code, filed_year, line,
    sum(up_6) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS up_6,
    sum(up_5) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS up_5,
    sum(up_4) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS up_4,
    sum(up_3) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS up_3,
    sum(up_2) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS up_2,
    sum(up_1) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS up_1,
    sum(down_1) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS down_1,
    sum(down_2) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS down_2,
    sum(down_3) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS down_3,
    sum(down_4) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS down_4,
    sum(down_5) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS down_5,
    sum(down_6) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line) AS down_6
  FROM gains
),
runs AS (
  SELECT sorted_by, question, state_code, filed_year,
    up_6 - least(0, min(up_6) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS up_6,
    up_5 - least(0, min(up_5) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS up_5,
    up_4 - least(0, min(up_4) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS up_4,
    up_3 - least(0, min(up_3) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS up_3,
    up_2 - least(0, min(up_2) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS up_2,
    up_1 - least(0, min(up_1) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS up_1,
    down_1 - least(0, min(down_1) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS down_1,
    down_2 - least(0, min(down_2) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS down_2,
    down_3 - least(0, min(down_3) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS down_3,
    down_4 - least(0, min(down_4) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS down_4,
    down_5 - least(0, min(down_5) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS down_5,
    down_6 - least(0, min(down_6) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY line)) AS down_6
  FROM running
),
best AS (
  SELECT sorted_by, question, state_code, filed_year,
    max(up_6) AS up_6,
    max(up_5) AS up_5,
    max(up_4) AS up_4,
    max(up_3) AS up_3,
    max(up_2) AS up_2,
    max(up_1) AS up_1,
    max(down_1) AS down_1,
    max(down_2) AS down_2,
    max(down_3) AS down_3,
    max(down_4) AS down_4,
    max(down_5) AS down_5,
    max(down_6) AS down_6
  FROM runs GROUP BY sorted_by, question, state_code, filed_year
),
distances AS (
  SELECT * FROM (VALUES (-6), (-5), (-4), (-3), (-2), (-1), (1), (2), (3), (4), (5), (6)) AS list (rows_away)
),
fits AS (
  SELECT sorted_by, question, state_code, filed_year, rows_away,
    CASE rows_away
      WHEN -6 THEN up_6
      WHEN -5 THEN up_5
      WHEN -4 THEN up_4
      WHEN -3 THEN up_3
      WHEN -2 THEN up_2
      WHEN -1 THEN up_1
      WHEN 1 THEN down_1
      WHEN 2 THEN down_2
      WHEN 3 THEN down_3
      WHEN 4 THEN down_4
      WHEN 5 THEN down_5
      WHEN 6 THEN down_6
    END AS fit
  FROM distances CROSS JOIN best
),
ranked AS (
  SELECT *, row_number() OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY fit DESC, rows_away) AS place,
    lead(fit) OVER (PARTITION BY sorted_by, question, state_code, filed_year ORDER BY fit DESC, rows_away) AS next_best
  FROM fits
),
found AS (
  SELECT *, row_number() OVER (PARTITION BY question, state_code, filed_year ORDER BY fit - next_best DESC, sorted_by) AS place_of_list
  FROM ranked WHERE place = 1 AND fit > 14
)
SELECT question, state_code AS "State_Abbr", CAST(filed_year AS BIGINT) AS "Year", sorted_by, CAST(rows_away AS BIGINT) AS rows_away,
  fit, next_best,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('numbers_on_their_own_row.', found.question) AND answer."State_Abbr" = found.state_code
      AND answer.years = found.filed_year
  ) AS answered
FROM found WHERE place_of_list = 1
