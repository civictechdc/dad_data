-- Totals below one of their parts that the office's other answers prove right: what came back less what was counted,
-- or the other parts together, give exactly the total. Then the part is wrong, and a correction may not name the total,
-- unless all parts together fit the office's other years far better: then the total may leave a kind out.
-- Three more proofs: all parts but one give exactly the total, so that part is too many; the total is exactly twice its parts,
-- so the total is wrong and the parts are right; and where registered and active voters are the same number although there are
-- inactive ones, the surveys before and after show which of the two that number is. The first needs a second sign, since a total can also leave a real part out: the part
-- repeats another part or the total, another list of parts gives the total too, or the office's other years fit it.
-- Two proofs for totals that have two lists: one full list gives exactly the total and the other doesn't, so the other list is wrong;
-- and a number above 0 next to a total of 0 is right where its own list by kind of voter gives exactly that number.
WITH answers AS (
  SELECT eavs_row_id, max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_returned, max(CASE WHEN question = 'mail_count' THEN number END) AS mail_counted,
    max(CASE WHEN question = 'prov_tot' THEN number END) AS provisional, max(CASE WHEN question = 'prov_countfull' THEN number END) AS provisional_counted,
    max(CASE WHEN question = 'prov_countpart' THEN number END) AS provisional_counted_in_part,
    max(CASE WHEN question = 'count_tot' THEN number END) AS overseas_counted, max(CASE WHEN question = 'rej_tot' THEN number END) AS overseas_rejected
  FROM survey_unmarked_numbers
  WHERE question IN ('mail_ret', 'mail_count', 'prov_tot', 'prov_countfull', 'prov_countpart', 'count_tot', 'rej_tot')
  GROUP BY eavs_row_id
),
questions AS (
  SELECT total, list AS parts, question,
    TRY_CAST(first_year AS BIGINT) AS first_year,
    TRY_CAST(last_year AS BIGINT) AS last_year,
    -- Each of the 12 checked totals has at most 2 lists: reg_tot (kind=1, source=2) and confnotc_tot (answer=1, reason=2).
    CASE WHEN (total = 'reg_tot' AND list = 'source') OR (total = 'confnotc_tot' AND list = 'reason') THEN 2 ELSE 1 END AS list_slot
  FROM survey_lists
  WHERE adds_up AND total IN ('mail_rej_tot', 'prov_rej_tot', 'confnotc_tot', 'remov_tot', 'reg_tot', 'reg_valid', 'reg_dup', 'reg_rej', 'turnout_tot', 'trans_tot', 'retrn_tot', 'count_tot')
    AND list <> 'way of sending' AND question <> 'retrn_oth'
),
question_totals AS (
  SELECT DISTINCT total FROM questions
),
-- Numbers marked because a total and its parts don't fit, or because registered voters leave out or include the inactive ones.
marked AS (
  SELECT numbers.eavs_row_id, numbers.question,
    max(CASE WHEN regexp_like(correction.erratum_id, '(ITS_PARTS?|COUNTS_OTHER_VOTERS)$') THEN 1 ELSE 0 END) = 1 AS by_parts,
    max(CASE WHEN regexp_like(correction.erratum_id, '(ITS_PARTS?|ITS_SOURCE|REPEATS_THE_TOTAL|DO_NOT_FIT_ALL_FORMS|ADD_UP_TO_MORE)$') THEN 1 ELSE 0 END) = 1 AS by_lists,
    max(CASE WHEN regexp_like(correction.erratum_id, 'ZEROS_IN_A_LIST$') THEN 1 ELSE 0 END) = 1 AS by_zeros
  FROM (
    SELECT survey_row, erratum_id, wrong_columns
    FROM survey_corrections
    WHERE level = 'row'
      AND regexp_like(erratum_id, '(ITS_PARTS?|COUNTS_OTHER_VOTERS|ITS_SOURCE|REPEATS_THE_TOTAL|DO_NOT_FIT_ALL_FORMS|ADD_UP_TO_MORE|ZEROS_IN_A_LIST)$')
  ) correction
  JOIN survey_numbers numbers ON regexp_replace(numbers.eavs_row_id, '[|][0-9]+$', '') = correction.survey_row
  WHERE regexp_like(numbers.question, correction.wrong_columns)
  GROUP BY numbers.eavs_row_id, numbers.question
),
-- Single-reference spillable aggregation per (eavs_row_id, total) computing ALL 3 total-vs-parts proofs at once:
-- (1) other_answers (preserving multi-list confnotc_tot while excluding reg_tot/source),
-- (2) parts_without_one (collecting exact sorted part values? No: directly detecting extra & twin via 2nd pass ONLY on ~2k over_lists,
--     or single-pass max/sum + compact join). Here total_cands is referenced EXACTLY ONCE!
total_cands AS (
  SELECT eavs_row_id, question, number,
    all_max AS parts_largest,
    all_sum - all_max AS parts_other,
    greatest(coalesce(l1_max, l2_max), coalesce(l2_max, l1_max)) AS bp_largest,
    greatest(coalesce(l1_sum, l2_sum), coalesce(l2_sum, l1_sum)) AS bp_parts_added,
    (l1_cnt > 0 AND l1_sum = number) OR (l2_cnt > 0 AND l2_sum = number) AS adds_up,
    number >= 20 AND ((l1_cnt > 0 AND number = 2 * l1_sum) OR (l2_cnt > 0 AND number = 2 * l2_sum)) AS is_double,
    (l1_cnt > 0 AND number = 2 * l1_sum AND l1_mk > 0) OR (l2_cnt > 0 AND number = 2 * l2_sum AND l2_mk > 0) AS double_part_marked,
    number >= 20 AND l1_cnt > 0 AND l1_sum - number >= 10 AND l1_sum - number <= l1_max AS l1_over,
    number >= 20 AND l2_cnt > 0 AND l2_sum - number >= 10 AND l2_sum - number <= l2_max AS l2_over,
    l1_sum - number AS l1_target,
    l2_sum - number AS l2_target,
    all_cnt > 0 AND all_max > number AND all_max <> number + (all_sum - all_max) AS cand_other_answers
  FROM (
    SELECT eavs_row_id, total AS question,
      max(CASE WHEN src = 0 THEN number END) AS number,
      count(CASE WHEN src = 1 AND NOT (total = 'reg_tot' AND list_slot = 2) THEN 1 END) AS all_cnt,
      max(CASE WHEN src = 1 AND NOT (total = 'reg_tot' AND list_slot = 2) THEN number END) AS all_max,
      sum(CASE WHEN src = 1 AND NOT (total = 'reg_tot' AND list_slot = 2) THEN number END) AS all_sum,
      count(CASE WHEN src = 1 AND list_slot = 1 THEN 1 END) AS l1_cnt,
      max(CASE WHEN src = 1 AND list_slot = 1 THEN number END) AS l1_max,
      sum(CASE WHEN src = 1 AND list_slot = 1 THEN number END) AS l1_sum,
      count(CASE WHEN src = 2 AND list_slot = 1 THEN 1 END) AS l1_mk,
      count(CASE WHEN src = 1 AND list_slot = 2 THEN 1 END) AS l2_cnt,
      max(CASE WHEN src = 1 AND list_slot = 2 THEN number END) AS l2_max,
      sum(CASE WHEN src = 1 AND list_slot = 2 THEN number END) AS l2_sum,
      count(CASE WHEN src = 2 AND list_slot = 2 THEN 1 END) AS l2_mk
    FROM (
      SELECT n.eavs_row_id, qt.total, 0 AS list_slot, n.number, 0 AS src
      FROM question_totals qt
      JOIN survey_numbers n ON n.question = qt.total
      UNION ALL
      SELECT n.eavs_row_id, q.total, q.list_slot, n.number, 1 AS src
      FROM questions q
      JOIN survey_numbers n ON n.question = q.question
      WHERE (q.first_year IS NULL OR CAST(split_part(n.eavs_row_id, '|', 1) AS BIGINT) >= q.first_year)
        AND (q.last_year IS NULL OR CAST(split_part(n.eavs_row_id, '|', 1) AS BIGINT) <= q.last_year)
      UNION ALL
      SELECT m.eavs_row_id, q.total, q.list_slot, 0.0 AS number, 2 AS src
      FROM (SELECT eavs_row_id, question FROM marked WHERE by_parts) m
      JOIN questions q ON q.question = m.question
      JOIN survey_numbers n ON n.eavs_row_id = m.eavs_row_id AND n.question = m.question
      WHERE (q.first_year IS NULL OR CAST(split_part(m.eavs_row_id, '|', 1) AS BIGINT) >= q.first_year)
        AND (q.last_year IS NULL OR CAST(split_part(m.eavs_row_id, '|', 1) AS BIGINT) <= q.last_year)
    ) combined
    GROUP BY eavs_row_id, total
    HAVING max(CASE WHEN src = 0 THEN number END) IS NOT NULL
  ) agg
  WHERE (all_cnt > 0 AND all_max > number AND all_max <> number + (all_sum - all_max))
    OR (number >= 20 AND ((l1_cnt > 0 AND number = 2 * l1_sum) OR (l2_cnt > 0 AND number = 2 * l2_sum)))
    OR (number >= 20 AND ((l1_cnt > 0 AND l1_sum - number >= 10 AND l1_sum - number <= l1_max)
                       OR (l2_cnt > 0 AND l2_sum - number >= 10 AND l2_sum - number <= l2_max)))
),
-- Match exact leftover part & twin count on the ~2,000 over-sum candidates in a single streaming LEFT JOIN (total_cands on tiny build side!).
cands_with_over AS (
  SELECT c.eavs_row_id, c.question, c.number, c.parts_largest, c.parts_other,
    c.bp_largest, c.bp_parts_added, c.adds_up, c.is_double, c.double_part_marked, c.cand_other_answers,
    c.l1_over, c.l2_over, c.l1_target, c.l2_target,
    count(CASE WHEN p.list_slot = 1 AND c.l1_over AND p.number = c.l1_target THEN 1 END) AS l1_hits,
    count(CASE WHEN p.list_slot = 2 AND c.l2_over AND p.number = c.l2_target THEN 1 END) AS l2_hits
  FROM total_cands c
  LEFT JOIN (
    SELECT n.eavs_row_id, q.total, q.list_slot, n.number
    FROM questions q
    JOIN survey_numbers n ON n.question = q.question
    WHERE (q.first_year IS NULL OR CAST(split_part(n.eavs_row_id, '|', 1) AS BIGINT) >= q.first_year)
      AND (q.last_year IS NULL OR CAST(split_part(n.eavs_row_id, '|', 1) AS BIGINT) <= q.last_year)
  ) p ON (c.l1_over OR c.l2_over) AND p.eavs_row_id = c.eavs_row_id AND p.total = c.question
    AND ((p.list_slot = 1 AND c.l1_over AND p.number = c.l1_target)
      OR (p.list_slot = 2 AND c.l2_over AND p.number = c.l2_target))
  GROUP BY c.eavs_row_id, c.question, c.number, c.parts_largest, c.parts_other,
    c.bp_largest, c.bp_parts_added, c.adds_up, c.is_double, c.double_part_marked, c.cand_other_answers,
    c.l1_over, c.l2_over, c.l1_target, c.l2_target
),
-- Attach other-year medians (all >= 0 for other_answers, > 0 for parts_without_one) in ONE streaming LEFT JOIN (cands_with_over is ~2k rows on build side!).
cands_enriched AS (
  SELECT c.eavs_row_id, c.question, c.number, c.parts_largest, c.parts_other,
    c.bp_largest, c.bp_parts_added, c.adds_up, c.is_double, c.double_part_marked, c.cand_other_answers,
    c.l1_hits > 0 OR c.l2_hits > 0 AS has_over_part,
    (c.l1_hits >= 2 OR (c.l1_hits >= 1 AND c.l1_target = c.number)
      OR c.l2_hits >= 2 OR (c.l2_hits >= 1 AND c.l2_target = c.number)) AS is_repeated,
    CASE WHEN count(u.number) >= 3 THEN median(u.number) END AS usual_all,
    CASE WHEN count(CASE WHEN u.number > 0 THEN 1 END) >= 3 THEN median(CASE WHEN u.number > 0 THEN u.number END) END AS usual_pos
  FROM cands_with_over c
  LEFT JOIN (
    SELECT u.question, u."State_Abbr", u.office_code, CAST(u."Year" AS VARCHAR) AS yr_str, u.number
    FROM question_totals qt
    JOIN survey_unmarked_numbers u ON u.question = qt.total
  ) u ON (c.cand_other_answers OR c.l1_hits > 0 OR c.l2_hits > 0)
    AND u.question = c.question
    AND u."State_Abbr" = split_part(c.eavs_row_id, '|', 2)
    AND u.office_code = coalesce(nullif(split_part(c.eavs_row_id, '|', 3), 'NA'), split_part(c.eavs_row_id, '|', 4))
    AND u.yr_str <> split_part(c.eavs_row_id, '|', 1)
  GROUP BY c.eavs_row_id, c.question, c.number, c.parts_largest, c.parts_other,
    c.bp_largest, c.bp_parts_added, c.adds_up, c.is_double, c.double_part_marked, c.cand_other_answers,
    c.l1_hits, c.l2_hits, c.l1_target, c.l2_target
),
-- Every total that one of these corrections names, next to each of its lists.
full_lists AS (
  SELECT eavs_row_id, question, list, number,
    sum(CASE WHEN src = 0 THEN part_num END) AS parts_added,
    max(CASE WHEN src = 0 THEN part_num END) AS largest_part,
    sum(CASE WHEN src = 0 THEN part_num END) = number
      AND count(CASE WHEN src = 0 AND part_num > 0 THEN 1 END) >= 2
      AND count(CASE WHEN src = 1 AND part_num > 0 THEN 1 END) > 0
      AND (question <> 'reg_tot' OR list <> 'kind' OR max(CASE WHEN src = 0 AND part_q IN ('reg_updt', 'reg_injurischng', 'reg_outjurischng') THEN part_num ELSE 0 END) > 0) AS proves
  FROM (
    SELECT total.eavs_row_id, total.question, list.list, total.number, part.question AS part_q, part.number AS part_num, 0 AS src
    FROM (SELECT eavs_row_id, question FROM marked WHERE by_lists) m
    JOIN survey_numbers total ON total.eavs_row_id = m.eavs_row_id AND total.question = m.question AND total.number >= 20
    JOIN survey_lists list ON list.total = total.question AND list.adds_up
    JOIN survey_numbers part ON part.eavs_row_id = total.eavs_row_id AND part.question = list.question
    WHERE (TRY_CAST(list.first_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) >= TRY_CAST(list.first_year AS BIGINT))
      AND (TRY_CAST(list.last_year AS BIGINT) IS NULL OR CAST(split_part(total.eavs_row_id, '|', 1) AS BIGINT) <= TRY_CAST(list.last_year AS BIGINT))
    UNION ALL
    SELECT total.eavs_row_id, total.question, list.list, total.number, part.question AS part_q, part.number AS part_num, 1 AS src
    FROM (SELECT eavs_row_id, question FROM marked WHERE by_lists) m
    JOIN survey_numbers total ON total.eavs_row_id = m.eavs_row_id AND total.question = m.question AND total.number >= 20
    JOIN survey_lists list ON list.total = total.question AND list.adds_up
    JOIN survey_unmarked_numbers part ON part.eavs_row_id = total.eavs_row_id AND part.question = list.question
    WHERE (TRY_CAST(list.first_year AS BIGINT) IS NULL OR part."Year" >= TRY_CAST(list.first_year AS BIGINT))
      AND (TRY_CAST(list.last_year AS BIGINT) IS NULL OR part."Year" <= TRY_CAST(list.last_year AS BIGINT))
  ) fl
  GROUP BY eavs_row_id, question, list, number
  HAVING count(CASE WHEN src = 0 THEN 1 END) > 0
),
split_numbers AS (
  SELECT num_row.eavs_row_id, num_row.question, num_row.number, max(part.number) AS largest_part
  FROM (SELECT eavs_row_id, question FROM marked WHERE by_zeros) m
  JOIN survey_numbers zero ON zero.eavs_row_id = m.eavs_row_id AND zero.question = m.question AND zero.number = 0
  JOIN survey_lists parent ON parent.total = zero.question AND parent.list <> 'voter'
  JOIN survey_numbers num_row ON num_row.eavs_row_id = zero.eavs_row_id AND num_row.question = parent.question AND num_row.number > 0
  JOIN survey_lists list ON list.total = num_row.question AND list.list = 'voter'
  JOIN survey_numbers part ON part.eavs_row_id = num_row.eavs_row_id AND part.question = list.question
  WHERE (TRY_CAST(parent.first_year AS BIGINT) IS NULL OR CAST(split_part(zero.eavs_row_id, '|', 1) AS BIGINT) >= TRY_CAST(parent.first_year AS BIGINT))
    AND (TRY_CAST(parent.last_year AS BIGINT) IS NULL OR CAST(split_part(zero.eavs_row_id, '|', 1) AS BIGINT) <= TRY_CAST(parent.last_year AS BIGINT))
    AND (TRY_CAST(list.first_year AS BIGINT) IS NULL OR CAST(split_part(num_row.eavs_row_id, '|', 1) AS BIGINT) >= TRY_CAST(list.first_year AS BIGINT))
    AND (TRY_CAST(list.last_year AS BIGINT) IS NULL OR CAST(split_part(num_row.eavs_row_id, '|', 1) AS BIGINT) <= TRY_CAST(list.last_year AS BIGINT))
  GROUP BY num_row.eavs_row_id, num_row.question, parent.total, num_row.number HAVING sum(part.number) = num_row.number
),
registered AS (
  SELECT eavs_row_id,
    CAST(split_part(eavs_row_id, '|', 1) AS BIGINT) AS "Year",
    split_part(eavs_row_id, '|', 2) AS "State_Abbr",
    coalesce(nullif(split_part(eavs_row_id, '|', 3), 'NA'), split_part(eavs_row_id, '|', 4)) AS office_code,
    max(CASE WHEN src = 0 AND question = 'regist_tot' THEN number END) AS registered,
    max(CASE WHEN src = 0 AND question = 'regist_actv' THEN number END) AS active,
    max(CASE WHEN src = 0 AND question = 'regist_inctv' THEN number END) AS inactive,
    count(CASE WHEN src = 0 THEN 1 END) - count(CASE WHEN src = 1 THEN 1 END) AS marked_answers
  FROM (
    SELECT eavs_row_id, question, number, 0 AS src
    FROM survey_numbers WHERE question IN ('regist_tot', 'regist_actv', 'regist_inctv')
    UNION ALL
    SELECT eavs_row_id, question, number, 1 AS src
    FROM survey_unmarked_numbers WHERE question IN ('regist_tot', 'regist_actv', 'regist_inctv')
  ) reg_both
  GROUP BY eavs_row_id
  HAVING count(CASE WHEN src = 0 THEN 1 END) > 0
),
-- What the surveys before and after lead us to expect via single-pass window lag/lead (no self-join!).
expected AS (
  SELECT eavs_row_id, registered AS number, inactive,
    exp((ln(prev_reg) + ln(next_reg)) / 2.0) AS registered,
    exp((ln(prev_act) + ln(next_act)) / 2.0) AS active
  FROM (
    SELECT eavs_row_id, "Year", registered, active, inactive,
      lag("Year") OVER w AS prev_yr, lead("Year") OVER w AS next_yr,
      lag(registered) OVER w AS prev_reg, lead(registered) OVER w AS next_reg,
      lag(active) OVER w AS prev_act, lead(active) OVER w AS next_act,
      lag(marked_answers) OVER w AS prev_mk, lead(marked_answers) OVER w AS next_mk
    FROM registered
    WINDOW w AS (PARTITION BY "State_Abbr", office_code ORDER BY "Year")
  ) r
  WHERE registered = active AND inactive >= 10 AND inactive < registered
    AND prev_yr = "Year" - 2 AND next_yr = "Year" + 2
    AND prev_mk = 0 AND next_mk = 0
    AND prev_act > 0 AND prev_reg > 1.01 * prev_act
    AND next_act > 0 AND next_reg > 1.01 * next_act
),
voters AS (
  SELECT eavs_row_id, number, registered, active,
    abs(ln(number / registered)) + abs(ln((number - inactive) / active)) AS off_as_all,
    abs(ln((number + inactive) / registered)) + abs(ln(number / active)) AS off_as_active
  FROM expected
),
proven AS (
  SELECT c.eavs_row_id, c.question,
    CASE s.k WHEN 1 THEN 'other_answers' WHEN 2 THEN 'parts_without_one' ELSE 'twice_its_parts' END AS proof,
    c.number,
    CASE WHEN s.k = 1 THEN c.parts_largest ELSE c.bp_largest END AS largest_part,
    CASE WHEN s.k = 1 THEN c.parts_other ELSE c.bp_parts_added - c.bp_largest END AS other_parts,
    CASE WHEN s.k = 1 THEN c.sum_of_answers ELSE CAST(NULL AS DOUBLE) END AS sum_of_answers,
    CASE s.k WHEN 1 THEN c.usual_all WHEN 2 THEN c.usual_pos ELSE CAST(NULL AS DOUBLE) END AS usual_number,
    CASE WHEN s.k = 1 THEN coalesce(abs(ln((c.number + 1) / (c.usual_all + 1))) >= 1.1
      AND 2 * abs(ln((c.parts_largest + c.parts_other + 1) / (c.usual_all + 1))) < abs(ln((c.number + 1) / (c.usual_all + 1))), FALSE)
      ELSE FALSE END AS other_years_disagree,
    CASE WHEN s.k = 3 THEN c.double_part_marked ELSE CAST(NULL AS BOOLEAN) END AS double_part_marked
  FROM (
    SELECT e.*,
      CASE e.question
        WHEN 'mail_rej_tot' THEN CASE WHEN a.mail_counted > 0 THEN a.mail_returned - a.mail_counted END
        WHEN 'prov_rej_tot' THEN CASE WHEN a.provisional_counted > 0 THEN a.provisional - a.provisional_counted - coalesce(a.provisional_counted_in_part, 0) END
        WHEN 'retrn_tot' THEN CASE WHEN a.overseas_counted > 0 THEN a.overseas_counted + a.overseas_rejected END
      END AS sum_of_answers
    FROM cands_enriched e
    LEFT JOIN answers a ON a.eavs_row_id = e.eavs_row_id
  ) c
  CROSS JOIN (VALUES (1), (2), (3)) AS s (k)
  WHERE (s.k = 1 AND c.cand_other_answers AND (c.sum_of_answers = c.number OR (c.number > 0 AND c.parts_other = c.number)))
    OR (s.k = 2 AND c.has_over_part AND (c.is_repeated OR c.adds_up
      OR (abs(ln(c.number / c.usual_pos)) <= 0.2 AND abs(ln(c.bp_parts_added / c.usual_pos)) >= 0.2 + abs(ln(c.number / c.usual_pos)))))
    OR (s.k = 3 AND c.is_double)
  UNION ALL
  SELECT eavs_row_id, question, 'one_full_list', number, max(largest_part), number - max(largest_part),
    CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), FALSE, CAST(NULL AS BOOLEAN)
  FROM full_lists GROUP BY eavs_row_id, question, number
  HAVING max(CASE WHEN proves THEN 1 ELSE 0 END) = 1 AND max(CASE WHEN parts_added > 0 AND parts_added <> number THEN 1 ELSE 0 END) = 1
  UNION ALL
  SELECT DISTINCT eavs_row_id, question, 'own_list_next_to_zero', number, largest_part, number - largest_part,
    CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), FALSE, CAST(NULL AS BOOLEAN)
  FROM split_numbers
  UNION ALL
  SELECT eavs_row_id, CASE WHEN off_as_all < off_as_active THEN 'regist_tot' ELSE 'regist_actv' END, 'surveys_before_and_after', number,
    CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE),
    CASE WHEN off_as_all < off_as_active THEN registered ELSE active END, FALSE, CAST(NULL AS BOOLEAN)
  FROM voters WHERE 2 * least(off_as_all, off_as_active) <= greatest(off_as_all, off_as_active)
)
SELECT proven.eavs_row_id, proven.question, proven.proof, CAST(split_part(proven.eavs_row_id, '|', 1) AS BIGINT) AS "Year",
  split_part(proven.eavs_row_id, '|', 2) AS "State_Abbr", split_part(proven.eavs_row_id, '|', 4) AS office_name,
  proven.number, proven.largest_part, proven.other_parts, proven.sum_of_answers, proven.usual_number, proven.other_years_disagree,
  coalesce(CASE proven.proof WHEN 'twice_its_parts' THEN proven.double_part_marked WHEN 'one_full_list' THEN marked.by_lists
    WHEN 'own_list_next_to_zero' THEN marked.by_zeros ELSE marked.by_parts END, FALSE) AS is_marked,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('proven_total_stays.', proven.question) AND answer."State_Abbr" = split_part(proven.eavs_row_id, '|', 2)
      AND answer.years = split_part(proven.eavs_row_id, '|', 1) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM proven
LEFT JOIN marked ON marked.eavs_row_id = proven.eavs_row_id AND marked.question = proven.question
LEFT JOIN survey_place_codes code ON code.eavs_row_id = proven.eavs_row_id
