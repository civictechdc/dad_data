-- Two offices that each have numbers like the other's in other years, over all their questions or in one section.
-- Two pair tiers avoid false positives while catching real swaps, keeping the 511k-pair `near` path slim and avoiding
-- extra scans of `survey_usual_numbers` so exact `median()` stays comfortably inside the 4 GB DocSpec pool:
--   `near`: at most six lines apart by name or code (existing thresholds).
--   `namesake`: independent-city / same-name-county pairs via narrow equi-joins (questions >= 3, fit >= 3.5,
--               >= 2.5x usual registration gap, avg swap residual <= 1.0 spread, skipping staggered notice states).
WITH offices AS (
  SELECT eavs_row_id, split_part(eavs_row_id, '|', 1) AS filed_year, split_part(eavs_row_id, '|', 2) AS state_code,
    split_part(eavs_row_id, '|', 3) AS office_code, split_part(eavs_row_id, '|', 4) AS office_name,
    CASE left(split_part(eavs_row_id, '|', 3), 5)
      WHEN '29189' THEN 'FIPS_29189_29510' WHEN '29510' THEN 'FIPS_29189_29510'
      WHEN '24005' THEN 'FIPS_24005_24510' WHEN '24510' THEN 'FIPS_24005_24510'
      WHEN '51059' THEN 'FIPS_51059_51600' WHEN '51600' THEN 'FIPS_51059_51600'
      WHEN '51067' THEN 'FIPS_51067_51620' WHEN '51620' THEN 'FIPS_51067_51620'
      WHEN '51159' THEN 'FIPS_51159_51760' WHEN '51760' THEN 'FIPS_51159_51760'
      WHEN '51161' THEN 'FIPS_51161_51770' WHEN '51770' THEN 'FIPS_51161_51770'
      ELSE regexp_replace(upper(split_part(eavs_row_id, '|', 4)), '\s+(CITY|COUNTY|PARISH|BOROUGH|MUNICIPALITY)$', '')
    END AS namesake_key,
    CASE
      WHEN left(split_part(eavs_row_id, '|', 3), 5) IN ('29510', '24510', '51600', '51620', '51760', '51770') THEN 1
      WHEN left(split_part(eavs_row_id, '|', 3), 5) IN ('29189', '24005', '51059', '51067', '51159', '51161') THEN 2
      WHEN regexp_like(upper(split_part(eavs_row_id, '|', 4)), ' CITY$') THEN 1
      WHEN regexp_like(upper(split_part(eavs_row_id, '|', 4)), ' COUNTY$') THEN 2
      ELSE 0
    END AS ns_line,
    row_number() OVER (ORDER BY eavs_row_id) AS office_number
  FROM survey_place_codes WHERE split_part(eavs_row_id, '|', 5) = '1'
),
-- How far an office usually is from its other years: a question that jumps around proves less.
-- Only confnotc/confrsn unify as `notices` and polling/precinct/pworker/dropbox as `polling`.
spreads AS (
  SELECT question, split_part(eavs_row_id, '|', 2) AS state_code,
    CASE WHEN regexp_like(question, '^(pollplace|precinct|pworker|dropbox)') THEN 'polling'
      WHEN regexp_like(question, '^(confnotc|confrsn)_') THEN 'notices'
      ELSE split_part(question, '_', 1) END AS section,
    greatest(median(abs(size - usual_size)), 0.25) AS spread,
    question IN ('regist_tot', 'regist_actv', 'turnout_tot') AS changes_little,
    row_number() OVER (ORDER BY question, split_part(eavs_row_id, '|', 2)) AS question_number
  FROM survey_usual_numbers WHERE usual_size IS NOT NULL GROUP BY question, split_part(eavs_row_id, '|', 2)
),
scaled AS (
  SELECT offices.office_number, spreads.question_number, spreads.section, spreads.changes_little,
    numbers.size / spreads.spread AS size, numbers.usual_size / spreads.spread AS usual_size,
    CASE WHEN spreads.question = 'regist_tot' THEN numbers.usual_size END AS reg_usual,
    spreads.question = 'confnotc_tot' AS is_confnotc_tot
  FROM offices JOIN survey_usual_numbers numbers ON numbers.eavs_row_id = offices.eavs_row_id
    JOIN spreads ON spreads.question = numbers.question AND spreads.state_code = offices.state_code
  WHERE numbers.usual_size IS NOT NULL AND numbers.above_zero
),
lists AS (
  SELECT 'name' AS sorted_by, filed_year, state_code, office_number,
    CAST(row_number() OVER (PARTITION BY filed_year, state_code ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code) AS BIGINT) AS line
  FROM offices
  UNION ALL
  SELECT 'code', filed_year, state_code, office_number, CAST(row_number() OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name) AS BIGINT)
  FROM offices
  UNION ALL
  SELECT concat('ns:', namesake_key), filed_year, state_code, office_number, CAST(ns_line AS BIGINT)
  FROM offices
  WHERE namesake_key <> '' AND ns_line > 0
),
steps AS (SELECT * FROM (VALUES (1), (2), (3), (4), (5), (6)) AS list (step)),
wanted AS (
  SELECT sorted_by, filed_year, state_code, office_number, line + step AS other_line
  FROM lists CROSS JOIN steps
  WHERE sorted_by IN ('name', 'code') OR step = 1
),
pairs AS (
  SELECT least(wanted.office_number, lists.office_number) AS office_number,
    greatest(wanted.office_number, lists.office_number) AS other_number,
    bool_or(wanted.sorted_by IN ('name', 'code')) AS is_near,
    bool_or(wanted.sorted_by NOT IN ('name', 'code')) AS is_namesake
  FROM wanted JOIN lists ON lists.sorted_by = wanted.sorted_by AND lists.filed_year = wanted.filed_year
    AND lists.state_code = wanted.state_code AND lists.line = wanted.other_line
  GROUP BY least(wanted.office_number, lists.office_number), greatest(wanted.office_number, lists.office_number)
),
first AS (
  SELECT pairs.office_number, pairs.other_number, pairs.is_near, pairs.is_namesake, one.question_number, one.size, one.usual_size, one.reg_usual
  FROM pairs JOIN scaled one ON one.office_number = pairs.office_number
),
gains AS (
  SELECT one.office_number, one.other_number, one.is_near, one.is_namesake, other.section,
    least(abs(one.size - one.usual_size), 4) - least(abs(other.size - one.usual_size), 4) AS gain,
    least(abs(other.size - other.usual_size), 4) - least(abs(one.size - other.usual_size), 4) AS other_gain,
    other.changes_little AND abs(one.size - other.size) > 1 AND abs(one.size - one.usual_size) > 4 * abs(other.size - one.usual_size)
      AND abs(other.size - other.usual_size) > 4 * abs(one.size - other.usual_size) AS proves_a_trade,
    CASE WHEN one.is_namesake AND one.reg_usual IS NOT NULL AND other.reg_usual IS NOT NULL
      THEN abs(one.reg_usual - other.reg_usual) END AS reg_gap,
    CASE WHEN one.is_namesake THEN abs(other.size - one.usual_size) END AS swap_resid,
    CASE WHEN one.is_namesake THEN abs(one.size - other.usual_size) END AS other_swap_resid,
    CASE WHEN one.is_namesake AND other.is_confnotc_tot THEN abs(other.size - one.usual_size) END AS tot_swap_resid,
    CASE WHEN one.is_namesake AND other.is_confnotc_tot THEN abs(one.size - other.usual_size) END AS tot_other_swap_resid
  FROM scaled other JOIN first one ON one.other_number = other.office_number AND one.question_number = other.question_number
  WHERE one.size <> other.size
),
by_section AS (
  SELECT office_number, other_number, is_near, is_namesake, section, count(*) AS questions, sum(gain) AS gain, sum(other_gain) AS other_gain,
    bool_or(proves_a_trade) AS by_one_question, max(reg_gap) AS reg_gap,
    sum(swap_resid) AS sum_sr, sum(other_swap_resid) AS sum_osr,
    max(tot_swap_resid) AS tot_sr, max(tot_other_swap_resid) AS tot_osr
  FROM gains GROUP BY office_number, other_number, is_near, is_namesake, section
),
scored AS (
  SELECT office_number, other_number, is_near, is_namesake, coalesce(section, 'all') AS section, sum(questions) AS questions,
    sum(gain) / sqrt(sum(questions)) AS fit, sum(other_gain) / sqrt(sum(questions)) AS other_fit,
    bool_or(by_one_question) AND section IS NOT NULL AS by_one_question,
    sum(sum_sr) / sum(questions) AS avg_sr, sum(sum_osr) / sum(questions) AS avg_osr,
    max(tot_sr) AS tot_sr, max(tot_osr) AS tot_osr,
    max(max(reg_gap)) OVER (PARTITION BY office_number, other_number) AS pair_reg_gap
  FROM by_section
  GROUP BY GROUPING SETS ((office_number, other_number, is_near, is_namesake), (office_number, other_number, is_near, is_namesake, section))
),
found AS (
  -- Real namesake city/county pairs sort 1 row apart by name (is_near = TRUE), so evaluate `namesake` whenever a pair
  -- does not already meet `near`'s stricter thresholds rather than gating it on NOT is_near.
  SELECT office_number, other_number, section, questions, fit, other_fit, by_one_question,
    CASE
      WHEN is_near AND (section = 'all' OR questions >= 5 OR by_one_question)
        AND (by_one_question OR least(fit, other_fit) >= CASE section WHEN 'all' THEN 3.5 WHEN 'polling' THEN 4 ELSE 5 END)
        THEN 'near'
      WHEN is_namesake AND (section = 'all' OR questions >= 3) AND least(fit, other_fit) >= 3.5
        AND coalesce(pair_reg_gap, 0) >= ln(2.5)
        AND avg_sr <= 1.0 AND avg_osr <= 1.0
        AND (section <> 'notices' OR (coalesce(tot_sr, avg_sr) <= 1.0 AND coalesce(tot_osr, avg_osr) <= 1.0))
        THEN 'namesake'
      ELSE 'near'
    END AS pair_kind
  FROM scored
  WHERE (is_near AND (section = 'all' OR questions >= 5 OR by_one_question) AND least(fit, other_fit) > 2)
    OR (is_namesake AND (section = 'all' OR questions >= 3) AND least(fit, other_fit) >= 3.5
      AND coalesce(pair_reg_gap, 0) >= ln(2.5)
      AND avg_sr <= 1.0 AND avg_osr <= 1.0
      AND (section <> 'notices' OR (coalesce(tot_sr, avg_sr) <= 1.0 AND coalesce(tot_osr, avg_osr) <= 1.0)))
)
SELECT one.eavs_row_id, other.eavs_row_id AS other_row_id, found.section, CAST(found.questions AS BIGINT) AS questions, found.fit, found.other_fit, found.by_one_question,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'offices_have_not_traded' AND answer."State_Abbr" = one.state_code
      AND answer.years = one.filed_year AND answer.place_id = one.office_code
  ) AS answered,
  found.pair_kind
FROM found JOIN offices one ON one.office_number = found.office_number
  JOIN offices other ON other.office_number = found.other_number
-- Guard `namesake` `notices` findings in staggered-notice states (keep 0-notice off-years to detect quadrennial cycles).
WHERE NOT (found.pair_kind = 'namesake' AND found.section = 'notices' AND EXISTS (
    SELECT 1 FROM (
      SELECT cur."Year" AS y, cur."State_Abbr" AS st
      FROM survey_unmarked_numbers cur
      JOIN survey_unmarked_numbers prev
        ON prev.question = 'confnotc_tot' AND prev.number >= 0
        AND prev."State_Abbr" = cur."State_Abbr" AND prev.office_code = cur.office_code AND prev."Year" = cur."Year" - 2
      WHERE cur.question = 'confnotc_tot' AND cur.number >= 0
        AND (cur.number > 0 OR prev.number > 0)
      GROUP BY cur."Year", cur."State_Abbr"
      HAVING count(*) >= 5
        AND 10 * count(CASE WHEN abs(ln(cur.number + 0.5) - ln(prev.number + 0.5)) > ln(5) THEN 1 END) > count(*)
    ) sn WHERE sn.y = CAST(one.filed_year AS BIGINT) AND sn.st = one.state_code
  ))
