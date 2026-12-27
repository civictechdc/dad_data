-- Two offices that each have numbers like the other's in other years, over all their questions or in one section.
-- Three pair tiers avoid false positives while catching real swaps:
--   `near`: at most six lines apart by name or code (existing thresholds).
--   `namesake`: independent-city / same-name-county pairs at any distance (questions >= 3, fit >= 3.5, >= 2.5x size gap).
--   `outlier`: any-distance pairs pre-filtered to +/-4x and +/-2.5-spread section outliers (questions >= 4, fit >= 6.0, 1:1 best match).
WITH offices AS (
  SELECT eavs_row_id, split_part(eavs_row_id, '|', 1) AS filed_year, split_part(eavs_row_id, '|', 2) AS state_code,
    split_part(eavs_row_id, '|', 3) AS office_code, split_part(eavs_row_id, '|', 4) AS office_name,
    regexp_replace(upper(split_part(eavs_row_id, '|', 4)), '\s+(CITY|COUNTY|PARISH|BOROUGH|MUNICIPALITY)$', '') AS base_name,
    CASE WHEN regexp_like(upper(split_part(eavs_row_id, '|', 4)), ' (CITY|COUNTY|PARISH|BOROUGH|MUNICIPALITY)$')
      THEN regexp_replace(upper(split_part(eavs_row_id, '|', 4)), '^.* ', '') ELSE '' END AS unit_kind,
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
  SELECT offices.office_number, offices.filed_year, offices.state_code, spreads.question_number,
    spreads.question = 'confnotc_tot' AS is_confnotc_tot, spreads.section, spreads.changes_little,
    numbers.size AS raw_size, numbers.usual_size AS raw_usual_size,
    numbers.size / spreads.spread AS size, numbers.usual_size / spreads.spread AS usual_size
  FROM offices JOIN survey_usual_numbers numbers ON numbers.eavs_row_id = offices.eavs_row_id
    JOIN spreads ON spreads.question = numbers.question AND spreads.state_code = offices.state_code
  WHERE numbers.usual_size IS NOT NULL AND numbers.above_zero
),
reg_size AS (
  SELECT offices.office_number, exp(numbers.usual_size) AS usual_reg
  FROM offices JOIN survey_usual_numbers numbers ON numbers.eavs_row_id = offices.eavs_row_id
  WHERE numbers.question = 'regist_tot' AND numbers.usual_size IS NOT NULL AND numbers.above_zero
),
-- Staggered notice-mailing guard: keep 0-notice off-years so quadrennial mailing cycles are detected.
notice_cycles AS (
  SELECT CAST("Year" AS VARCHAR) AS filed_year, "State_Abbr" AS state_code, office_code, number,
    lag(number) OVER (PARTITION BY "State_Abbr", office_code ORDER BY "Year") AS prev_number,
    lag("Year") OVER (PARTITION BY "State_Abbr", office_code ORDER BY "Year") AS prev_year,
    "Year" AS cur_year
  FROM survey_unmarked_numbers
  WHERE question = 'confnotc_tot' AND number >= 0
),
staggered_notices AS (
  SELECT filed_year, state_code
  FROM notice_cycles
  WHERE prev_year = cur_year - 2 AND (number > 0 OR prev_number > 0)
  GROUP BY filed_year, state_code
  HAVING count(*) >= 5
    AND 10 * count(CASE WHEN abs(ln(number + 0.5) - ln(prev_number + 0.5)) > ln(5) THEN 1 END) > count(*)
),
lists AS (
  SELECT 'name' AS sorted_by, filed_year, state_code, office_number,
    row_number() OVER (PARTITION BY filed_year, state_code ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code) AS line
  FROM offices
  UNION ALL
  SELECT 'code', filed_year, state_code, office_number, row_number() OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name)
  FROM offices
),
steps AS (SELECT * FROM (VALUES (1), (2), (3), (4), (5), (6)) AS list (step)),
wanted AS (SELECT sorted_by, filed_year, state_code, office_number, line + step AS other_line FROM lists CROSS JOIN steps),
near_pairs AS (
  SELECT DISTINCT least(wanted.office_number, lists.office_number) AS office_number, greatest(wanted.office_number, lists.office_number) AS other_number
  FROM wanted JOIN lists ON lists.sorted_by = wanted.sorted_by AND lists.filed_year = wanted.filed_year
    AND lists.state_code = wanted.state_code AND lists.line = wanted.other_line
),
namesake_fips AS (
  SELECT * FROM (VALUES
    ('29189', '29510'), ('24005', '24510'),
    ('51059', '51600'), ('51067', '51620'), ('51159', '51760'), ('51161', '51770')
  ) AS list (fips_a, fips_b)
),
namesake_pairs AS (
  SELECT DISTINCT least(a.office_number, b.office_number) AS office_number, greatest(a.office_number, b.office_number) AS other_number
  FROM offices a JOIN offices b
    ON b.filed_year = a.filed_year AND b.state_code = a.state_code AND b.office_number > a.office_number
  LEFT JOIN reg_size ra ON ra.office_number = a.office_number
  LEFT JOIN reg_size rb ON rb.office_number = b.office_number
  WHERE (
      EXISTS (SELECT 1 FROM namesake_fips nf WHERE (left(a.office_code, 5) = nf.fips_a AND left(b.office_code, 5) = nf.fips_b)
        OR (left(a.office_code, 5) = nf.fips_b AND left(b.office_code, 5) = nf.fips_a))
      OR (a.base_name <> '' AND a.base_name = b.base_name
        AND a.unit_kind IN ('CITY', 'COUNTY') AND b.unit_kind IN ('CITY', 'COUNTY') AND a.unit_kind <> b.unit_kind)
    )
    AND greatest(coalesce(ra.usual_reg, 0), coalesce(rb.usual_reg, 0)) >= 2.5 * greatest(least(coalesce(ra.usual_reg, 0), coalesce(rb.usual_reg, 0)), 1)
    AND coalesce(ra.usual_reg, 0) > 0 AND coalesce(rb.usual_reg, 0) > 0
),
-- Pre-filter strongly high/low section outliers (+/- 4x AND +/- 2.5 spreads) for the any-distance outlier tier.
-- Skip states where > 10% of offices in that section already shifted strongly (prevents O(N^2) pairings in shifted states).
section_outliers AS (
  SELECT office_number, filed_year, state_code, section,
    median(size - usual_size) AS med_scaled,
    median(raw_size - raw_usual_size) AS med_raw,
    median(raw_usual_size) AS med_usual
  FROM scaled
  GROUP BY office_number, filed_year, state_code, section
  HAVING (median(size - usual_size) >= 2.5 AND median(raw_size - raw_usual_size) >= ln(4))
    OR (median(size - usual_size) <= -2.5 AND median(raw_size - raw_usual_size) <= -ln(4))
),
shifted_sections AS (
  SELECT so.filed_year, so.state_code, so.section
  FROM section_outliers so
  JOIN (SELECT filed_year, state_code, section, count(DISTINCT office_number) AS total_offices FROM scaled GROUP BY filed_year, state_code, section) tot
    ON tot.filed_year = so.filed_year AND tot.state_code = so.state_code AND tot.section = so.section
  GROUP BY so.filed_year, so.state_code, so.section, tot.total_offices
  HAVING tot.total_offices >= 5 AND 10 * count(*) > tot.total_offices
),
outlier_pairs AS (
  SELECT DISTINCT least(hi.office_number, lo.office_number) AS office_number, greatest(hi.office_number, lo.office_number) AS other_number
  FROM section_outliers hi JOIN section_outliers lo
    ON lo.filed_year = hi.filed_year AND lo.state_code = hi.state_code AND lo.section = hi.section
    AND lo.med_scaled <= -2.5 AND hi.med_scaled >= 2.5
  LEFT JOIN near_pairs np ON np.office_number = least(hi.office_number, lo.office_number) AND np.other_number = greatest(hi.office_number, lo.office_number)
  LEFT JOIN namesake_pairs ns ON ns.office_number = least(hi.office_number, lo.office_number) AND ns.other_number = greatest(hi.office_number, lo.office_number)
  LEFT JOIN staggered_notices sn ON sn.filed_year = hi.filed_year AND sn.state_code = hi.state_code
  LEFT JOIN shifted_sections ss ON ss.filed_year = hi.filed_year AND ss.state_code = hi.state_code AND ss.section = hi.section
  LEFT JOIN reg_size rhi ON rhi.office_number = hi.office_number
  LEFT JOIN reg_size rlo ON rlo.office_number = lo.office_number
  WHERE np.office_number IS NULL AND ns.office_number IS NULL
    AND ss.filed_year IS NULL
    AND NOT (hi.section = 'notices' AND sn.filed_year IS NOT NULL)
    AND (rhi.usual_reg IS NULL OR rlo.usual_reg IS NULL OR (hi.med_usual < lo.med_usual AND rhi.usual_reg < rlo.usual_reg))
),
pairs AS (
  SELECT np.office_number, np.other_number, ns.office_number IS NOT NULL AS is_namesake, TRUE AS is_near, FALSE AS is_outlier
  FROM near_pairs np LEFT JOIN namesake_pairs ns ON ns.office_number = np.office_number AND ns.other_number = np.other_number
  UNION ALL
  SELECT ns.office_number, ns.other_number, TRUE, FALSE, FALSE
  FROM namesake_pairs ns LEFT JOIN near_pairs np ON np.office_number = ns.office_number AND np.other_number = ns.other_number
  WHERE np.office_number IS NULL
  UNION ALL
  SELECT office_number, other_number, FALSE, FALSE, TRUE FROM outlier_pairs
),
-- The numbers of each pair's first office. Tens of millions of rows, so keep only slim numeric/bool columns.
first AS (
  SELECT pairs.office_number, pairs.other_number, pairs.is_namesake, pairs.is_near, pairs.is_outlier,
    one.question_number, one.changes_little, one.size, one.usual_size
  FROM pairs JOIN scaled one ON one.office_number = pairs.office_number
),
-- One office gains at most 4 on a question, and nothing where both have the same number.
gains AS (
  SELECT one.office_number, one.other_number, one.is_namesake, one.is_near, one.is_outlier, other.filed_year, other.state_code, other.section,
    other.is_confnotc_tot,
    least(abs(one.size - one.usual_size), 4) - least(abs(other.size - one.usual_size), 4) AS gain,
    least(abs(other.size - other.usual_size), 4) - least(abs(one.size - other.usual_size), 4) AS other_gain,
    abs(other.size - one.usual_size) AS swap_resid,
    abs(one.size - other.usual_size) AS other_swap_resid,
    other.changes_little AND abs(one.size - other.size) > 1 AND abs(one.size - one.usual_size) > 4 * abs(other.size - one.usual_size)
      AND abs(other.size - other.usual_size) > 4 * abs(one.size - other.usual_size) AS proves_a_trade
  FROM scaled other JOIN first one ON one.other_number = other.office_number AND one.question_number = other.question_number
  WHERE one.size <> other.size
),
by_section AS (
  SELECT office_number, other_number, is_namesake, is_near, is_outlier, filed_year, state_code, section,
    count(*) AS questions, sum(gain) AS gain, sum(other_gain) AS other_gain,
    bool_or(proves_a_trade) AS by_one_question
  FROM gains GROUP BY office_number, other_number, is_namesake, is_near, is_outlier, filed_year, state_code, section
),
-- Compute median swap residuals only for the tiny namesake/outlier candidate sets so near_pairs stays streaming.
pair_resids AS (
  SELECT office_number, other_number, coalesce(section, 'all') AS section,
    median(swap_resid) AS med_swap_resid, median(other_swap_resid) AS med_other_swap_resid,
    max(CASE WHEN is_confnotc_tot THEN swap_resid END) AS tot_swap_resid,
    max(CASE WHEN is_confnotc_tot THEN other_swap_resid END) AS tot_other_swap_resid
  FROM gains
  WHERE is_namesake OR is_outlier
  GROUP BY GROUPING SETS (
    (office_number, other_number),
    (office_number, other_number, section)
  )
),
-- All questions together and each section, in one pass.
found_raw AS (
  SELECT b.office_number, b.other_number, b.is_namesake, b.is_near, b.is_outlier, b.filed_year, b.state_code,
    coalesce(b.section, 'all') AS section, sum(b.questions) AS questions,
    sum(b.gain) / sqrt(sum(b.questions)) AS fit, sum(b.other_gain) / sqrt(sum(b.questions)) AS other_fit,
    bool_or(b.by_one_question) AND b.section IS NOT NULL AS by_one_question
  FROM by_section b
  GROUP BY GROUPING SETS (
    (b.office_number, b.other_number, b.is_namesake, b.is_near, b.is_outlier, b.filed_year, b.state_code),
    (b.office_number, b.other_number, b.is_namesake, b.is_near, b.is_outlier, b.filed_year, b.state_code, b.section)
  )
  HAVING (b.is_near AND (b.section IS NULL OR sum(b.questions) >= 5 OR bool_or(b.by_one_question)))
    OR (b.is_namesake AND (b.section IS NULL OR sum(b.questions) >= 3))
    OR (b.is_outlier AND b.section IS NOT NULL AND sum(b.questions) >= 4)
),
found AS (
  SELECT f.*, pr.med_swap_resid, pr.med_other_swap_resid, pr.tot_swap_resid, pr.tot_other_swap_resid
  FROM found_raw f
  LEFT JOIN pair_resids pr
    ON pr.office_number = f.office_number AND pr.other_number = f.other_number AND pr.section = f.section
),
classified AS (
  SELECT f.*, sn.filed_year IS NOT NULL AS is_staggered,
    CASE
      WHEN f.is_near AND (f.by_one_question OR ((f.section = 'all' OR f.questions >= 5)
          AND least(f.fit, f.other_fit) >= CASE f.section WHEN 'all' THEN 3.5 WHEN 'polling' THEN 4 ELSE 5 END)) THEN 'near'
      WHEN f.is_namesake AND least(f.fit, f.other_fit) >= 3.5
        AND (f.section = 'all' OR f.questions >= 3)
        AND f.med_swap_resid <= 1.0 AND f.med_other_swap_resid <= 1.0
        AND NOT (f.section = 'notices' AND sn.filed_year IS NOT NULL)
        AND (f.section <> 'notices' OR (coalesce(f.tot_swap_resid, f.med_swap_resid) <= 1.0 AND coalesce(f.tot_other_swap_resid, f.med_other_swap_resid) <= 1.0)) THEN 'namesake'
      WHEN f.is_outlier AND f.section <> 'all' AND f.questions >= 4 AND least(f.fit, f.other_fit) >= 6.0
        AND f.med_swap_resid <= 1.0 AND f.med_other_swap_resid <= 1.0
        AND NOT (f.section = 'notices' AND sn.filed_year IS NOT NULL) THEN 'outlier'
      ELSE NULL
    END AS pair_kind
  FROM found f
  LEFT JOIN staggered_notices sn ON sn.filed_year = f.filed_year AND sn.state_code = f.state_code
),
filtered AS (
  SELECT * FROM classified
  WHERE least(fit, other_fit) > 2 AND (
    (pair_kind = 'near' AND (by_one_question OR (section = 'all' OR questions >= 5)))
    OR (pair_kind = 'namesake' AND least(fit, other_fit) >= 3.5 AND (section = 'all' OR questions >= 3)
      AND med_swap_resid <= 1.0 AND med_other_swap_resid <= 1.0
      AND NOT (section = 'notices' AND is_staggered)
      AND (section <> 'notices' OR (coalesce(tot_swap_resid, med_swap_resid) <= 1.0 AND coalesce(tot_other_swap_resid, med_other_swap_resid) <= 1.0)))
    OR (pair_kind = 'outlier' AND section <> 'all' AND questions >= 4 AND least(fit, other_fit) >= 6.0
      AND med_swap_resid <= 1.0 AND med_other_swap_resid <= 1.0
      AND NOT (section = 'notices' AND is_staggered))
  )
),
dedup_outliers AS (
  SELECT * FROM filtered WHERE pair_kind <> 'outlier'
  UNION ALL
  SELECT * FROM (
    SELECT * FROM filtered WHERE pair_kind = 'outlier'
    QUALIFY row_number() OVER (PARTITION BY filed_year, state_code, section, office_number ORDER BY least(fit, other_fit) DESC, other_number) = 1
      AND row_number() OVER (PARTITION BY filed_year, state_code, section, other_number ORDER BY least(fit, other_fit) DESC, office_number) = 1
  ) best_o
)
SELECT one.eavs_row_id, other.eavs_row_id AS other_row_id, found.section, CAST(found.questions AS BIGINT) AS questions, found.fit, found.other_fit, found.by_one_question,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'offices_have_not_traded' AND answer."State_Abbr" = one.state_code
      AND answer.years = one.filed_year AND answer.place_id = one.office_code
  ) AS answered,
  found.pair_kind
FROM dedup_outliers found JOIN offices one ON one.office_number = found.office_number
  JOIN offices other ON other.office_number = found.other_number
