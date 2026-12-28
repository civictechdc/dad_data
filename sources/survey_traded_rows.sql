-- Two offices that each have numbers like the other's in other years, over all their questions or in one section.
-- Two pair tiers avoid false positives while catching real swaps. To stay inside the 4 GB DocSpec spill pool, we avoid
-- `median()` over multi-operator joins (using an exact window-rank median), generate nearby pairs via `lead()`, keep
-- small lookup tables on the build side, and aggregate directly into `scored` with `GROUPING SETS`:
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
    END AS ns_line
  FROM survey_place_codes WHERE split_part(eavs_row_id, '|', 5) = '1'
),
namesake_pairs AS (
  SELECT DISTINCT least(a.eavs_row_id, b.eavs_row_id) AS eavs_row_id,
    greatest(a.eavs_row_id, b.eavs_row_id) AS other_row_id,
    a.state_code
  FROM offices a JOIN offices b
    ON b.filed_year = a.filed_year AND b.state_code = a.state_code
    AND b.namesake_key = a.namesake_key AND b.ns_line = 2
  WHERE a.namesake_key <> '' AND a.ns_line = 1
),
by_name AS (
  SELECT state_code, eavs_row_id,
    lead(eavs_row_id, 1) OVER (PARTITION BY filed_year, state_code ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code, eavs_row_id) AS n1,
    lead(eavs_row_id, 2) OVER (PARTITION BY filed_year, state_code ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code, eavs_row_id) AS n2,
    lead(eavs_row_id, 3) OVER (PARTITION BY filed_year, state_code ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code, eavs_row_id) AS n3,
    lead(eavs_row_id, 4) OVER (PARTITION BY filed_year, state_code ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code, eavs_row_id) AS n4,
    lead(eavs_row_id, 5) OVER (PARTITION BY filed_year, state_code ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code, eavs_row_id) AS n5,
    lead(eavs_row_id, 6) OVER (PARTITION BY filed_year, state_code ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code, eavs_row_id) AS n6
  FROM offices
),
by_code AS (
  SELECT state_code, eavs_row_id,
    lead(eavs_row_id, 1) OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name, eavs_row_id) AS n1,
    lead(eavs_row_id, 2) OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name, eavs_row_id) AS n2,
    lead(eavs_row_id, 3) OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name, eavs_row_id) AS n3,
    lead(eavs_row_id, 4) OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name, eavs_row_id) AS n4,
    lead(eavs_row_id, 5) OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name, eavs_row_id) AS n5,
    lead(eavs_row_id, 6) OVER (PARTITION BY filed_year, state_code ORDER BY office_code, office_name, eavs_row_id) AS n6
  FROM offices
),
steps AS (SELECT * FROM (VALUES (1), (2), (3), (4), (5), (6)) AS list (step)),
raw_pairs AS (
  SELECT eavs_row_id AS a_id,
    CASE step WHEN 1 THEN n1 WHEN 2 THEN n2 WHEN 3 THEN n3 WHEN 4 THEN n4 WHEN 5 THEN n5 ELSE n6 END AS b_id,
    state_code, true AS is_near, false AS is_namesake
  FROM by_name CROSS JOIN steps
  WHERE CASE step WHEN 1 THEN n1 WHEN 2 THEN n2 WHEN 3 THEN n3 WHEN 4 THEN n4 WHEN 5 THEN n5 ELSE n6 END IS NOT NULL
  UNION ALL
  SELECT eavs_row_id AS a_id,
    CASE step WHEN 1 THEN n1 WHEN 2 THEN n2 WHEN 3 THEN n3 WHEN 4 THEN n4 WHEN 5 THEN n5 ELSE n6 END AS b_id,
    state_code, true AS is_near, false AS is_namesake
  FROM by_code CROSS JOIN steps
  WHERE CASE step WHEN 1 THEN n1 WHEN 2 THEN n2 WHEN 3 THEN n3 WHEN 4 THEN n4 WHEN 5 THEN n5 ELSE n6 END IS NOT NULL
  UNION ALL
  SELECT eavs_row_id, other_row_id, state_code, false, true
  FROM namesake_pairs
),
pairs AS (
  SELECT least(a_id, b_id) AS eavs_row_id, greatest(a_id, b_id) AS other_row_id, state_code,
    bool_or(is_near) AS is_near, bool_or(is_namesake) AS is_namesake
  FROM raw_pairs
  GROUP BY least(a_id, b_id), greatest(a_id, b_id), state_code
),
-- How far an office usually is from its other years: a question that jumps around proves less.
-- Only confnotc/confrsn unify as `notices` and polling/precinct/pworker/dropbox as `polling`.
spread_ranked AS (
  SELECT question, split_part(eavs_row_id, '|', 2) AS state_code, abs(size - usual_size) AS miss,
    CAST(row_number() OVER (PARTITION BY question, split_part(eavs_row_id, '|', 2) ORDER BY abs(size - usual_size)) AS BIGINT) AS rn,
    CAST(count(*) OVER (PARTITION BY question, split_part(eavs_row_id, '|', 2)) AS BIGINT) AS cnt
  FROM survey_usual_numbers
  WHERE usual_size IS NOT NULL
),
spreads AS (
  SELECT question, state_code,
    CASE WHEN regexp_like(question, '^(pollplace|precinct|pworker|dropbox)') THEN 'polling'
      WHEN regexp_like(question, '^(confnotc|confrsn)_') THEN 'notices'
      ELSE split_part(question, '_', 1) END AS section,
    greatest(avg(miss), 0.25) AS spread,
    question IN ('regist_tot', 'regist_actv', 'turnout_tot') AS changes_little
  FROM spread_ranked
  WHERE rn = CAST(floor((cnt + 1) / 2.0) AS BIGINT) OR rn = CAST(floor((cnt + 2) / 2.0) AS BIGINT)
  GROUP BY question, state_code
),
first AS (
  SELECT p.eavs_row_id, p.other_row_id, p.state_code, p.is_near, p.is_namesake,
    one.question, one.size AS one_size, one.usual_size AS one_usual
  FROM pairs p
  JOIN survey_usual_numbers one ON one.eavs_row_id = p.eavs_row_id
  WHERE one.usual_size IS NOT NULL AND one.above_zero
),
paired AS (
  SELECT one.eavs_row_id, one.other_row_id, one.state_code, one.is_near, one.is_namesake,
    one.question, one.one_size, one.one_usual, other.size AS other_size, other.usual_size AS other_usual
  FROM survey_usual_numbers other
  JOIN first one ON one.other_row_id = other.eavs_row_id AND one.question = other.question
  WHERE other.usual_size IS NOT NULL AND other.above_zero AND one.one_size <> other.size
),
gains AS (
  SELECT p.eavs_row_id, p.other_row_id, p.is_near, p.is_namesake, s.section,
    least(abs(p.one_size - p.one_usual) / s.spread, 4) - least(abs(p.other_size - p.one_usual) / s.spread, 4) AS gain,
    least(abs(p.other_size - p.other_usual) / s.spread, 4) - least(abs(p.one_size - p.other_usual) / s.spread, 4) AS other_gain,
    s.changes_little AND abs(p.one_size - p.other_size) / s.spread > 1
      AND abs(p.one_size - p.one_usual) > 4 * abs(p.other_size - p.one_usual)
      AND abs(p.other_size - p.other_usual) > 4 * abs(p.one_size - p.other_usual) AS proves_a_trade,
    CASE WHEN p.is_namesake THEN abs(p.other_size - p.one_usual) / s.spread END AS swap_resid,
    CASE WHEN p.is_namesake THEN abs(p.one_size - p.other_usual) / s.spread END AS other_swap_resid,
    CASE WHEN p.is_namesake AND s.question = 'confnotc_tot' THEN abs(p.other_size - p.one_usual) / s.spread END AS tot_swap_resid,
    CASE WHEN p.is_namesake AND s.question = 'confnotc_tot' THEN abs(p.one_size - p.other_usual) / s.spread END AS tot_other_swap_resid
  FROM spreads s
  JOIN paired p ON p.question = s.question AND p.state_code = s.state_code
),
scored AS (
  SELECT eavs_row_id, other_row_id, is_near, is_namesake, coalesce(section, 'all') AS section,
    count(*) AS questions,
    sum(gain) / sqrt(count(*)) AS fit,
    sum(other_gain) / sqrt(count(*)) AS other_fit,
    bool_or(proves_a_trade) AND section IS NOT NULL AS by_one_question,
    sum(swap_resid) / count(*) AS avg_sr,
    sum(other_swap_resid) / count(*) AS avg_osr,
    max(tot_swap_resid) AS tot_sr,
    max(tot_other_swap_resid) AS tot_osr
  FROM gains
  GROUP BY GROUPING SETS (
    (eavs_row_id, other_row_id, is_near, is_namesake),
    (eavs_row_id, other_row_id, is_near, is_namesake, section)
  )
),
ns_reg_gap AS (
  SELECT p.eavs_row_id, p.other_row_id, abs(one.usual_size - other.usual_size) AS pair_reg_gap
  FROM namesake_pairs p
  JOIN survey_usual_numbers one
    ON one.eavs_row_id = p.eavs_row_id AND one.question = 'regist_tot'
    AND one.usual_size IS NOT NULL AND one.above_zero
  JOIN survey_usual_numbers other
    ON other.eavs_row_id = p.other_row_id AND other.question = 'regist_tot'
    AND other.usual_size IS NOT NULL AND other.above_zero
  WHERE one.size <> other.size
),
found AS (
  -- Real namesake city/county pairs sort 1 row apart by name (is_near = TRUE), so evaluate `namesake` whenever a pair
  -- does not already meet `near`'s stricter thresholds rather than gating it on NOT is_near.
  SELECT s.eavs_row_id, s.other_row_id, s.section, s.questions, s.fit, s.other_fit, s.by_one_question,
    CASE
      WHEN s.is_near AND (s.section = 'all' OR s.questions >= 5 OR s.by_one_question)
        AND (s.by_one_question OR least(s.fit, s.other_fit) >= CASE s.section WHEN 'all' THEN 3.5 WHEN 'polling' THEN 4 ELSE 5 END)
        THEN 'near'
      WHEN s.is_namesake AND (s.section = 'all' OR s.questions >= 3) AND least(s.fit, s.other_fit) >= 3.5
        AND coalesce(g.pair_reg_gap, 0) >= ln(2.5)
        AND s.avg_sr <= 1.0 AND s.avg_osr <= 1.0
        AND (s.section <> 'notices' OR (coalesce(s.tot_sr, s.avg_sr) <= 1.0 AND coalesce(s.tot_osr, s.avg_osr) <= 1.0))
        THEN 'namesake'
      ELSE 'near'
    END AS pair_kind
  FROM ns_reg_gap g
  RIGHT JOIN scored s ON g.eavs_row_id = s.eavs_row_id AND g.other_row_id = s.other_row_id
  WHERE (s.is_near AND (s.section = 'all' OR s.questions >= 5 OR s.by_one_question) AND least(s.fit, s.other_fit) > 2)
    OR (s.is_namesake AND (s.section = 'all' OR s.questions >= 3) AND least(s.fit, s.other_fit) >= 3.5
      AND coalesce(g.pair_reg_gap, 0) >= ln(2.5)
      AND s.avg_sr <= 1.0 AND s.avg_osr <= 1.0
      AND (s.section <> 'notices' OR (coalesce(s.tot_sr, s.avg_sr) <= 1.0 AND coalesce(s.tot_osr, s.avg_osr) <= 1.0)))
)
SELECT found.eavs_row_id, found.other_row_id, found.section, CAST(found.questions AS BIGINT) AS questions,
  found.fit, found.other_fit, found.by_one_question,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = 'offices_have_not_traded'
      AND answer."State_Abbr" = split_part(found.eavs_row_id, '|', 2)
      AND answer.years = split_part(found.eavs_row_id, '|', 1)
      AND answer.place_id = split_part(found.eavs_row_id, '|', 3)
  ) AS answered,
  found.pair_kind
FROM found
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
    ) sn WHERE sn.y = CAST(split_part(found.eavs_row_id, '|', 1) AS BIGINT) AND sn.st = split_part(found.eavs_row_id, '|', 2)
  ))
