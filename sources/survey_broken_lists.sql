-- Lists of parts that contradict their total, in one office and one year:
-- the parts of a total that is marked as wrong, but they have no mark and add up to exactly that total. A single
-- part can be right where the total left out the others, so it counts only where both are far above or far below the office's usual numbers;
-- parts that add up to more than their total;
-- and zeros for every part, or for the ballots counted, where another answer shows that there were some.
WITH list_defs AS (
  SELECT total, list AS parts, question,
    TRY_CAST(first_year AS BIGINT) AS first_year,
    TRY_CAST(last_year AS BIGINT) AS last_year
  FROM survey_lists
  WHERE adds_up AND total <> 'regist_tot'
),
list_questions AS (
  SELECT DISTINCT question FROM list_defs WHERE question NOT IN ('turnout_allmail', 'count_oth')
  UNION
  SELECT DISTINCT total FROM list_defs
),
asked AS (
  SELECT split_part(n.eavs_row_id, '|', 1) AS survey_year, n.question, count(*) AS offices
  FROM list_questions lq
  JOIN survey_numbers n ON n.question = lq.question
  GROUP BY split_part(n.eavs_row_id, '|', 1), n.question
),
offices AS (
  SELECT split_part(eavs_row_id, '|', 1) AS survey_year, count(DISTINCT eavs_row_id) AS offices
  FROM survey_place_codes
  GROUP BY split_part(eavs_row_id, '|', 1)
),
-- What the survey asked in each year. A fifth of the offices is enough, since many states leave whole lists blank.
questions AS (
  SELECT asked.survey_year, lists.total, lists.parts, asked.question, FALSE AS is_total,
    5 * asked.offices >= offices.offices AS is_common
  FROM list_defs lists
  JOIN asked ON asked.question = lists.question
  JOIN offices ON offices.survey_year = asked.survey_year
  -- Voters in all-mail elections can also stand under the voters by mail, and in 2016 most offices gave the
  -- third kind of voter on top of the ballots counted. Active and inactive voters have their own check.
  WHERE lists.question NOT IN ('turnout_allmail', 'count_oth')
    AND (lists.first_year IS NULL OR CAST(asked.survey_year AS BIGINT) >= lists.first_year)
    AND (lists.last_year IS NULL OR CAST(asked.survey_year AS BIGINT) <= lists.last_year)
  UNION ALL
  SELECT DISTINCT asked.survey_year, lists.total, lists.parts, asked.question, TRUE, FALSE
  FROM list_defs lists
  JOIN asked ON asked.question = lists.total
  WHERE (lists.first_year IS NULL OR CAST(asked.survey_year AS BIGINT) >= lists.first_year)
    AND (lists.last_year IS NULL OR CAST(asked.survey_year AS BIGINT) <= lists.last_year)
),
wanted AS (
  SELECT survey_year, total, parts, question, is_total, is_common,
    count(CASE WHEN is_common THEN 1 END) OVER (PARTITION BY survey_year, total, parts) AS common
  FROM questions
),
-- Single-reference spillable aggregation combining survey_numbers (src=0), survey_unmarked_numbers (src=1),
-- and survey_usual_numbers (src=2) without any multi-million-row hash joins or duplicate CTE expansion.
added AS (
  SELECT eavs_row_id, total, parts,
    max(CASE WHEN src = 0 THEN common END) AS common,
    max(CASE WHEN src = 0 AND is_total THEN val END) AS number,
    count(CASE WHEN src = 0 AND is_total THEN 1 END) > 0
      AND count(CASE WHEN src = 1 AND is_total THEN 1 END) = 0 AS is_marked,
    sum(CASE WHEN src = 0 AND NOT is_total THEN val END) AS parts_added,
    coalesce(sum(CASE WHEN src = 1 AND NOT is_total THEN val END), 0) AS unmarked_added,
    count(CASE WHEN src = 0 AND NOT is_total THEN 1 END) AS given,
    count(CASE WHEN src = 0 AND is_common THEN 1 END) AS common_given,
    count(CASE WHEN src = 0 AND NOT is_total AND val > 0 THEN 1 END) AS above_zero,
    count(CASE WHEN src = 0 AND NOT is_total AND val > 0 THEN 1 END)
      - count(CASE WHEN src = 1 AND NOT is_total AND val > 0 THEN 1 END) AS marked_above_zero,
    count(CASE WHEN src = 1 AND NOT is_total THEN 1 END) AS unmarked,
    max(CASE WHEN src = 2 AND is_total THEN val END) AS total_distance,
    max(CASE WHEN src = 2 AND NOT is_total AND is_pos THEN val END) AS part_distance
  FROM (
    SELECT n.eavs_row_id, w.total, w.parts, w.is_total, w.is_common, w.common, n.number AS val, FALSE AS is_pos, 0 AS src
    FROM wanted w
    JOIN survey_numbers n ON n.question = w.question AND split_part(n.eavs_row_id, '|', 1) = w.survey_year
    UNION ALL
    SELECT u.eavs_row_id, w.total, w.parts, w.is_total, w.is_common, w.common, u.number AS val, FALSE AS is_pos, 1 AS src
    FROM wanted w
    JOIN survey_unmarked_numbers u ON u.question = w.question AND CAST(u."Year" AS VARCHAR) = w.survey_year
    UNION ALL
    SELECT us.eavs_row_id, w.total, w.parts, w.is_total, FALSE AS is_common, CAST(NULL AS BIGINT) AS common,
      us.size - us.usual_size AS val, us.above_zero AS is_pos, 2 AS src
    FROM wanted w
    JOIN survey_usual_numbers us ON us.question = w.question AND split_part(us.eavs_row_id, '|', 1) = w.survey_year
  ) all_sides
  GROUP BY eavs_row_id, total, parts
  HAVING count(CASE WHEN src = 0 THEN 1 END) > 0
),
-- Compare only the reasons the office answered. Sum by state, year and reason before
-- the windows so that the current year can be removed without joining offices to each other.
mail_by_year AS (
  SELECT u."State_Abbr", u."Year", u.question, sum(u.number) AS ballots
  FROM list_defs l
  JOIN survey_unmarked_numbers u ON u.question = l.question
  WHERE l.total = 'mail_rej_tot' AND l.parts = 'reason'
    AND (l.first_year IS NULL OR u."Year" >= l.first_year)
    AND (l.last_year IS NULL OR u."Year" <= l.last_year)
  GROUP BY u."State_Abbr", u."Year", u.question
),
mail_history AS (
  SELECT "State_Abbr", "Year", question,
    sum(ballots) OVER (PARTITION BY "State_Abbr", question) - ballots AS for_reason,
    sum(ballots) OVER (PARTITION BY "State_Abbr")
      - sum(ballots) OVER (PARTITION BY "State_Abbr", "Year") AS for_all_reasons
  FROM mail_by_year
),
mail_majority AS (
  SELECT u.eavs_row_id
  FROM mail_history h
  JOIN survey_unmarked_numbers u ON u."State_Abbr" = h."State_Abbr" AND u."Year" = h."Year" AND u.question = h.question
  WHERE u.number = 0
  GROUP BY u.eavs_row_id
  HAVING 2 * sum(h.for_reason) > max(h.for_all_reasons)
),
ballots AS (
  SELECT eavs_row_id, max(CASE WHEN question = 'count_tot' THEN number END) AS counted,
    coalesce(max(CASE WHEN question = 'retrn_tot' THEN number END), 0) AS returned,
    coalesce(max(CASE WHEN question = 'rej_tot' THEN number END), 0) AS rejected,
    coalesce(max(CASE WHEN question = 'turnout_uocava' THEN number END), 0) AS voters,
    max(CASE WHEN question = 'mail_count' THEN number END) AS mail_counted,
    max(CASE WHEN question IN ('mail_trans_tot', 'mail_ret', 'turnout_mail', 'turnout_allmail') THEN number END) AS mail_shown
  FROM survey_unmarked_numbers
  WHERE question IN ('count_tot', 'retrn_tot', 'rej_tot', 'turnout_uocava', 'mail_count', 'mail_trans_tot', 'mail_ret', 'turnout_mail', 'turnout_allmail')
  GROUP BY eavs_row_id
  HAVING max(CASE WHEN question = 'count_tot' THEN number END) = 0
    OR max(CASE WHEN question = 'mail_count' THEN number END) = 0
),
young AS (
  SELECT eavs_row_id, number AS pre_registrations FROM survey_numbers WHERE question = 'reg_prereg'
),
-- Cross-list exact integer source-sum match pivoted per (eavs_row_id, parts) so all 3 totals in each swap family
-- are compared in ONE pass with zero self-joins and zero duplicate expansion.
swap_families AS (
  SELECT * FROM (VALUES
    ('source', 1, 'reg_valid', FALSE), ('source', 2, 'reg_dup', FALSE), ('source', 3, 'reg_rej', FALSE),
    ('voter', 1, 'trans_tot', TRUE), ('voter', 2, 'retrn_tot', TRUE), ('voter', 3, 'count_tot', TRUE),
    ('way of sending', 1, 'trans_tot', TRUE), ('way of sending', 2, 'retrn_tot', TRUE), ('way of sending', 3, 'count_tot', TRUE)
  ) AS fam (parts, slot, total, needs_both)
),
swap_lists AS (
  SELECT sf.parts, sf.slot, sf.total, sf.needs_both, l.question,
    TRY_CAST(l.first_year AS BIGINT) AS first_year,
    TRY_CAST(l.last_year AS BIGINT) AS last_year
  FROM swap_families sf
  JOIN survey_lists l ON l.total = sf.total AND l.list = sf.parts
  WHERE l.adds_up
),
swap_part_sums AS (
  SELECT s.eavs_row_id, s.parts, s.slot, s.total, s.needs_both,
    max(CASE WHEN s.src = 2 THEN s.number END) AS total_num,
    sum(CASE WHEN s.src = 0 THEN s.number END) AS all_sum,
    count(CASE WHEN s.src = 0 THEN 1 END) - count(CASE WHEN s.src = 1 THEN 1 END) AS marked_parts,
    coalesce(sum(CASE WHEN s.src = 1 THEN s.number END), 0) AS unmarked_sum,
    coalesce(sum(CASE WHEN s.src = 1 AND regexp_like(s.question, '_oth[0-9]*$') THEN s.number END), 0) AS oth_sum,
    max(CASE WHEN s.src = 1 AND regexp_like(s.question, '_oth[0-9]*$') THEN s.number END) AS max_oth,
    count(CASE WHEN s.src = 1 THEN 1 END) AS unmarked_parts
  FROM (
    SELECT n.eavs_row_id, sl.parts, sl.slot, sl.total, sl.needs_both, sl.question, n.number, 0 AS src
    FROM swap_lists sl
    JOIN survey_numbers n ON n.question = sl.question
    WHERE (sl.first_year IS NULL OR CAST(split_part(n.eavs_row_id, '|', 1) AS BIGINT) >= sl.first_year)
      AND (sl.last_year IS NULL OR CAST(split_part(n.eavs_row_id, '|', 1) AS BIGINT) <= sl.last_year)
    UNION ALL
    SELECT u.eavs_row_id, sl.parts, sl.slot, sl.total, sl.needs_both, sl.question, u.number, 1 AS src
    FROM swap_lists sl
    JOIN survey_unmarked_numbers u ON u.question = sl.question
    WHERE (sl.first_year IS NULL OR u."Year" >= sl.first_year)
      AND (sl.last_year IS NULL OR u."Year" <= sl.last_year)
    UNION ALL
    SELECT u.eavs_row_id, sf.parts, sf.slot, sf.total, sf.needs_both, u.question, u.number, 2 AS src
    FROM swap_families sf
    JOIN survey_unmarked_numbers u ON u.question = sf.total
    WHERE u.number >= 50
  ) s
  GROUP BY s.eavs_row_id, s.parts, s.slot, s.total, s.needs_both
  HAVING max(CASE WHEN s.src = 2 THEN s.number END) IS NOT NULL
),
-- Compute exact clean_sum_no_tot_dup (excluding any _oth* unmarked part equal to total_num) in a single slot-pivoted row.
swap_clean AS (
  SELECT s.eavs_row_id, s.parts, s.slot, s.total, s.needs_both,
    s.total_num, s.all_sum, s.marked_parts, s.unmarked_sum, s.unmarked_parts,
    s.unmarked_sum - coalesce(oth.dup_oth_sum, 0) AS clean_sum
  FROM swap_part_sums s
  LEFT JOIN (
    SELECT u.eavs_row_id, sl.parts, sl.slot, u.number AS oth_val, sum(u.number) AS dup_oth_sum
    FROM swap_lists sl
    JOIN survey_unmarked_numbers u ON u.question = sl.question
    WHERE regexp_like(sl.question, '_oth[0-9]*$')
      AND (sl.first_year IS NULL OR u."Year" >= sl.first_year)
      AND (sl.last_year IS NULL OR u."Year" <= sl.last_year)
    GROUP BY u.eavs_row_id, sl.parts, sl.slot, u.number
  ) oth ON oth.eavs_row_id = s.eavs_row_id AND oth.parts = s.parts AND oth.slot = s.slot AND oth.oth_val = s.total_num
),
swap_pivoted AS (
  SELECT eavs_row_id, parts, bool_or(needs_both) AS needs_both,
    max(CASE WHEN slot = 1 THEN total END) AS q1, max(CASE WHEN slot = 1 THEN total_num END) AS t1,
    max(CASE WHEN slot = 1 AND unmarked_parts >= 1 THEN all_sum END) AS a1,
    max(CASE WHEN slot = 1 AND unmarked_parts >= 1 THEN marked_parts END) AS m1,
    max(CASE WHEN slot = 1 AND unmarked_parts >= 1 THEN unmarked_sum END) AS u1,
    max(CASE WHEN slot = 1 AND unmarked_parts >= 1 THEN clean_sum END) AS c1,
    max(CASE WHEN slot = 2 THEN total END) AS q2, max(CASE WHEN slot = 2 THEN total_num END) AS t2,
    max(CASE WHEN slot = 2 AND unmarked_parts >= 1 THEN all_sum END) AS a2,
    max(CASE WHEN slot = 2 AND unmarked_parts >= 1 THEN marked_parts END) AS m2,
    max(CASE WHEN slot = 2 AND unmarked_parts >= 1 THEN unmarked_sum END) AS u2,
    max(CASE WHEN slot = 2 AND unmarked_parts >= 1 THEN clean_sum END) AS c2,
    max(CASE WHEN slot = 3 THEN total END) AS q3, max(CASE WHEN slot = 3 THEN total_num END) AS t3,
    max(CASE WHEN slot = 3 AND unmarked_parts >= 1 THEN all_sum END) AS a3,
    max(CASE WHEN slot = 3 AND unmarked_parts >= 1 THEN marked_parts END) AS m3,
    max(CASE WHEN slot = 3 AND unmarked_parts >= 1 THEN unmarked_sum END) AS u3,
    max(CASE WHEN slot = 3 AND unmarked_parts >= 1 THEN clean_sum END) AS c3
  FROM swap_clean
  GROUP BY eavs_row_id, parts
),
swap_pairs_eval AS (
  SELECT p.eavs_row_id, p.parts, p.needs_both,
    CASE pair.a WHEN 1 THEN p.q1 WHEN 2 THEN p.q2 ELSE p.q3 END AS total,
    CASE pair.b WHEN 1 THEN p.q1 WHEN 2 THEN p.q2 ELSE p.q3 END AS other_total,
    CASE pair.a WHEN 1 THEN p.t1 WHEN 2 THEN p.t2 ELSE p.t3 END AS ta,
    CASE pair.a WHEN 1 THEN p.a1 WHEN 2 THEN p.a2 ELSE p.a3 END AS aa,
    CASE pair.a WHEN 1 THEN p.m1 WHEN 2 THEN p.m2 ELSE p.m3 END AS ma,
    CASE pair.a WHEN 1 THEN p.u1 WHEN 2 THEN p.u2 ELSE p.u3 END AS ua,
    CASE pair.a WHEN 1 THEN p.c1 WHEN 2 THEN p.c2 ELSE p.c3 END AS ca,
    CASE pair.b WHEN 1 THEN p.t1 WHEN 2 THEN p.t2 ELSE p.t3 END AS tb,
    CASE pair.b WHEN 1 THEN p.a1 WHEN 2 THEN p.a2 ELSE p.a3 END AS ab,
    CASE pair.b WHEN 1 THEN p.m1 WHEN 2 THEN p.m2 ELSE p.m3 END AS mb,
    CASE pair.b WHEN 1 THEN p.u1 WHEN 2 THEN p.u2 ELSE p.u3 END AS ub,
    CASE pair.b WHEN 1 THEN p.c1 WHEN 2 THEN p.c2 ELSE p.c3 END AS cb
  FROM swap_pivoted p
  CROSS JOIN (VALUES (1, 2), (1, 3), (2, 1), (2, 3), (3, 1), (3, 2)) AS pair (a, b)
),
readings AS (
  SELECT added.eavs_row_id, total AS question, parts, number,
    CASE WHEN is_marked OR parts_added = 0 THEN parts_added ELSE unmarked_added END AS parts_added,
    CASE WHEN is_marked THEN CASE WHEN number >= 20 AND parts_added = number
        AND (above_zero >= 2 OR least(part_distance, total_distance + ln(1.5)) > ln(3)
          OR greatest(part_distance, total_distance - ln(1.5)) < -ln(3))
        AND marked_above_zero = 0 THEN 'parts_of_a_wrong_total' END
      -- Some states count pre-registrations among the sources of new registrations.
      WHEN 10 * unmarked_added >= 11 * (number + coalesce(pre_registrations, 0)) + 200 THEN 'parts_above_total'
      -- A blank can hold all the missing cases unless the answered reasons usually account for most rejections.
      WHEN parts_added = 0 AND given >= 2 AND unmarked > 0 AND (
        (number >= 20 AND common_given = common)
        OR (total = 'mail_rej_tot' AND parts = 'reason' AND number >= 10 AND mail_majority.eavs_row_id IS NOT NULL)
      ) THEN 'zeros_for_parts' END AS reading
  FROM mail_majority RIGHT JOIN added ON mail_majority.eavs_row_id = added.eavs_row_id
  LEFT JOIN young ON young.eavs_row_id = added.eavs_row_id AND added.total = 'reg_valid'
  UNION ALL
  SELECT eavs_row_id, total, concat(parts, ':', other_total), ta,
    CASE WHEN ua = tb THEN ua ELSE ca END, 'parts_match_other_total'
  FROM swap_pairs_eval
  WHERE ta IS NOT NULL AND tb IS NOT NULL AND ua IS NOT NULL
    AND ta <> tb AND abs(ta - tb) >= 20 AND 10 * abs(ta - tb) >= greatest(ta, tb)
    AND ma = 0 AND aa <> ta AND (ab IS NULL OR ab <> tb)
    AND (ua = tb OR (ca = tb AND ca <> ua)) AND ua <> ta
    AND (NOT needs_both OR (
      ub IS NOT NULL AND mb = 0 AND ab <> tb AND (aa IS NULL OR aa <> ta)
      AND (ub = ta OR (cb = ta AND cb <> ub)) AND ub <> tb
    ))
  UNION ALL
  SELECT b.eavs_row_id,
    CASE WHEN s.kind = 1 THEN 'count_tot' ELSE 'mail_count' END,
    CASE WHEN s.kind = 1 THEN 'ballots that came back or voters' ELSE 'ballots sent or returned, or voters' END,
    CASE WHEN s.kind = 1 THEN b.counted ELSE b.mail_counted END,
    CASE WHEN s.kind = 1 THEN greatest(b.returned - b.rejected, b.voters) ELSE b.mail_shown END,
    'zero_counted'
  FROM ballots b
  CROSS JOIN (VALUES (1), (2)) AS s (kind)
  WHERE (s.kind = 1 AND b.counted = 0 AND greatest(b.returned - b.rejected, b.voters) >= 20)
    OR (s.kind = 2 AND b.mail_counted = 0 AND b.mail_shown >= 20)
)
SELECT readings.eavs_row_id, readings.reading, readings.question, readings.parts, CAST(split_part(readings.eavs_row_id, '|', 1) AS BIGINT) AS "Year",
  split_part(readings.eavs_row_id, '|', 2) AS "State_Abbr", split_part(readings.eavs_row_id, '|', 4) AS office_name, readings.number, readings.parts_added,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('parts_can_be_right.', readings.question) AND answer."State_Abbr" = split_part(readings.eavs_row_id, '|', 2)
      AND answer.years = split_part(readings.eavs_row_id, '|', 1) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM readings LEFT JOIN survey_place_codes code ON code.eavs_row_id = readings.eavs_row_id
WHERE readings.reading IS NOT NULL
