-- States whose numbers as a whole can't be that year's. Each reading counts the offices, or the zeros, that show it.
WITH numbers AS (
  SELECT * FROM survey_unmarked_numbers
),
zeros AS (
  SELECT "State_Abbr", "Year", count(*) AS numbers, count(CASE WHEN number = 0 THEN 1 END) AS zeros
  FROM numbers WHERE "Year" >= 2008 GROUP BY "State_Abbr", "Year" HAVING count(*) >= 100
),
-- Per-list zero tracking over additive lists (excluding *_oth* and pre-2008).
-- A part is considered active only when >= 3 and >= 10% of offices with total > 0 report >= 1 in that state-year,
-- preventing stray positive cells next to -88/-77 valid skips from falsely tripping zeros_left_out.
list_defs AS (
  SELECT total, list, question, first_year, last_year FROM survey_lists WHERE adds_up
),
list_state_offices AS (
  SELECT t."State_Abbr", t."Year", d.total, d.list, count(DISTINCT t.eavs_row_id) AS pos_total_offices
  FROM (SELECT DISTINCT total, list FROM list_defs) d
  JOIN numbers t ON t.question = d.total
  WHERE t."Year" >= 2008 AND t.number > 0
  GROUP BY t."State_Abbr", t."Year", d.total, d.list
),
active_parts AS (
  SELECT part."State_Abbr", part."Year", d.total, d.list, d.question
  FROM list_defs d JOIN numbers part ON part.question = d.question
  JOIN numbers t ON t.eavs_row_id = part.eavs_row_id AND t.question = d.total AND t.number > 0
  JOIN list_state_offices lso ON lso."State_Abbr" = part."State_Abbr" AND lso."Year" = part."Year" AND lso.total = d.total AND lso.list = d.list
  WHERE part."Year" >= 2008 AND part.number >= 1
    AND NOT regexp_like(d.question, '_oth[0-9]*$')
    AND (TRY_CAST(d.first_year AS BIGINT) IS NULL OR part."Year" >= TRY_CAST(d.first_year AS BIGINT))
    AND (TRY_CAST(d.last_year AS BIGINT) IS NULL OR part."Year" <= TRY_CAST(d.last_year AS BIGINT))
  GROUP BY part."State_Abbr", part."Year", d.total, d.list, d.question, lso.pos_total_offices
  HAVING count(DISTINCT part.eavs_row_id) >= 3 AND 10 * count(DISTINCT part.eavs_row_id) >= lso.pos_total_offices
),
list_active_counts AS (
  SELECT "State_Abbr", "Year", total, list, count(*) AS active_parts_count
  FROM active_parts GROUP BY "State_Abbr", "Year", total, list HAVING count(*) >= 2
),
list_totals AS (
  SELECT t."State_Abbr", t."Year", lac.total, lac.list, t.eavs_row_id, t.number AS total_num, lac.active_parts_count
  FROM list_active_counts lac JOIN numbers t
    ON t."State_Abbr" = lac."State_Abbr" AND t."Year" = lac."Year" AND t.question = lac.total
  WHERE t."Year" >= 2008 AND t.number > 0
),
list_part_agg AS (
  SELECT p.eavs_row_id, d.total, d.list,
    sum(p.number) AS all_sum,
    count(CASE WHEN ap.question IS NOT NULL AND p.number = 0 THEN 1 END) AS zeros,
    count(ap.question) AS active_filled
  FROM list_defs d
  JOIN numbers p ON p.question = d.question
  LEFT JOIN active_parts ap
    ON ap."State_Abbr" = p."State_Abbr" AND ap."Year" = p."Year" AND ap.total = d.total AND ap.list = d.list AND ap.question = d.question
  WHERE p."Year" >= 2008
    AND (TRY_CAST(d.first_year AS BIGINT) IS NULL OR p."Year" >= TRY_CAST(d.first_year AS BIGINT))
    AND (TRY_CAST(d.last_year AS BIGINT) IS NULL OR p."Year" <= TRY_CAST(d.last_year AS BIGINT))
  GROUP BY p.eavs_row_id, d.total, d.list
),
list_zeros AS (
  SELECT lt."State_Abbr", lt."Year", lt.total, lt.list,
    count(*) AS offices,
    coalesce(sum(lpa.zeros), 0) AS zeros,
    sum(lt.active_parts_count) AS cells,
    CAST(coalesce(sum(lpa.zeros), 0) AS DOUBLE) / sum(lt.active_parts_count) AS zero_rate,
    count(CASE WHEN coalesce(lpa.all_sum, 0) = lt.total_num AND coalesce(lpa.active_filled, 0) < lt.active_parts_count THEN 1 END) AS forced_zero_offices
  FROM list_totals lt
  LEFT JOIN list_part_agg lpa ON lpa.eavs_row_id = lt.eavs_row_id AND lpa.total = lt.total AND lpa.list = lt.list
  GROUP BY lt."State_Abbr", lt."Year", lt.total, lt.list
),
-- Wide per-office columns for exact statewide additive double-count detection (A - B = C within +/- 1).
wide AS (
  SELECT "State_Abbr", "Year", eavs_row_id,
    max(CASE WHEN question = 'mail_trans_tot' THEN number END) AS mail_trans_tot,
    max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_ret,
    max(CASE WHEN question = 'mail_undel' THEN number END) AS mail_undel,
    max(CASE WHEN question = 'mail_spoil' THEN number END) AS mail_spoil,
    max(CASE WHEN question = 'mail_inperprov' THEN number END) AS mail_inperprov,
    max(CASE WHEN question = 'mail_unret' THEN number END) AS mail_unret,
    max(CASE WHEN question = 'mail_oth1' THEN number END) AS mail_oth1,
    max(CASE WHEN question = 'mail_oth2' THEN number END) AS mail_oth2,
    max(CASE WHEN question = 'mail_oth3' THEN number END) AS mail_oth3,
    max(CASE WHEN question = 'mail_count' THEN number END) AS mail_count,
    max(CASE WHEN question = 'mail_rej_tot' THEN number END) AS mail_rej_tot,
    max(CASE WHEN question = 'trans_tot' THEN number END) AS trans_tot,
    max(CASE WHEN question = 'retrn_tot' THEN number END) AS retrn_tot,
    max(CASE WHEN question = 'count_tot' THEN number END) AS count_tot,
    max(CASE WHEN question = 'turnout_tot' THEN number END) AS turnout_tot,
    max(CASE WHEN question = 'turnout_ed' THEN number END) AS turnout_ed,
    max(CASE WHEN question = 'turnout_ev' THEN number END) AS turnout_ev,
    max(CASE WHEN question = 'turnout_mail' THEN number END) AS turnout_mail,
    max(CASE WHEN question = 'turnout_uocava' THEN number END) AS turnout_uocava,
    max(CASE WHEN question = 'turnout_prov' THEN number END) AS turnout_prov,
    max(CASE WHEN question = 'turnout_oth' THEN number END) AS turnout_oth
  FROM numbers
  WHERE question IN (
    'mail_trans_tot', 'mail_ret', 'mail_undel', 'mail_spoil', 'mail_inperprov', 'mail_unret',
    'mail_oth1', 'mail_oth2', 'mail_oth3', 'mail_count', 'mail_rej_tot',
    'trans_tot', 'retrn_tot', 'count_tot',
    'turnout_tot', 'turnout_ed', 'turnout_ev', 'turnout_mail', 'turnout_uocava', 'turnout_prov', 'turnout_oth'
  )
  GROUP BY "State_Abbr", "Year", eavs_row_id
),
double_count_checks AS (
  SELECT "State_Abbr", "Year", 'mail_trans_tot_minus_parts_eq_trans_tot' AS list,
    mail_trans_tot - (mail_ret + coalesce(mail_undel, 0) + coalesce(mail_spoil, 0) + coalesce(mail_inperprov, 0) + coalesce(mail_unret, 0) + coalesce(mail_oth1, 0) + coalesce(mail_oth2, 0) + coalesce(mail_oth3, 0)) AS diff,
    trans_tot AS extra
  FROM wide WHERE mail_trans_tot IS NOT NULL AND mail_ret IS NOT NULL AND trans_tot >= 5
  UNION ALL
  SELECT "State_Abbr", "Year", 'mail_ret_minus_parts_eq_retrn_tot',
    mail_ret - (mail_count + mail_rej_tot), retrn_tot
  FROM wide WHERE mail_ret IS NOT NULL AND mail_count IS NOT NULL AND mail_rej_tot IS NOT NULL AND retrn_tot >= 5
  UNION ALL
  SELECT "State_Abbr", "Year", 'mail_count_minus_turnout_mail_eq_count_tot',
    mail_count - turnout_mail, count_tot
  FROM wide WHERE mail_count IS NOT NULL AND turnout_mail IS NOT NULL AND count_tot >= 5
  UNION ALL
  SELECT "State_Abbr", "Year", 'turnout_mail_minus_mail_count_eq_count_tot',
    turnout_mail - mail_count, count_tot
  FROM wide WHERE mail_count IS NOT NULL AND turnout_mail IS NOT NULL AND count_tot >= 5
  UNION ALL
  SELECT "State_Abbr", "Year", 'ways_minus_turnout_eq_turnout_uocava',
    (turnout_ed + coalesce(turnout_ev, 0) + coalesce(turnout_mail, 0) + coalesce(turnout_uocava, 0) + coalesce(turnout_prov, 0) + coalesce(turnout_oth, 0)) - turnout_tot,
    turnout_uocava
  FROM wide WHERE turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND turnout_uocava >= 5
  UNION ALL
  SELECT "State_Abbr", "Year", 'ways_minus_turnout_eq_count_tot',
    (turnout_ed + coalesce(turnout_ev, 0) + coalesce(turnout_mail, 0) + coalesce(turnout_uocava, 0) + coalesce(turnout_prov, 0) + coalesce(turnout_oth, 0)) - turnout_tot,
    count_tot
  FROM wide WHERE turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND count_tot >= 5
  UNION ALL
  SELECT "State_Abbr", "Year", 'ways_minus_turnout_eq_turnout_prov',
    (turnout_ed + coalesce(turnout_ev, 0) + coalesce(turnout_mail, 0) + coalesce(turnout_uocava, 0) + coalesce(turnout_prov, 0) + coalesce(turnout_oth, 0)) - turnout_tot,
    turnout_prov
  FROM wide WHERE turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND turnout_prov >= 5
  UNION ALL
  SELECT "State_Abbr", "Year", 'ways_minus_turnout_eq_turnout_ev',
    (turnout_ed + coalesce(turnout_ev, 0) + coalesce(turnout_mail, 0) + coalesce(turnout_uocava, 0) + coalesce(turnout_prov, 0) + coalesce(turnout_oth, 0)) - turnout_tot,
    turnout_ev
  FROM wide WHERE turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND turnout_ev >= 5
),
-- Military and overseas voters appear twice: as ballots counted and as a way of voting.
overseas AS (
  SELECT one."State_Abbr", one."Year", other."Year" AS other_year, count(*) AS offices
  FROM numbers one JOIN numbers other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code
    AND other.number = one.number
  WHERE one.question = 'turnout_uocava' AND other.question = 'count_tot' AND one.number >= 10
  GROUP BY one."State_Abbr", one."Year", other."Year"
),
again AS (
  SELECT one."State_Abbr", one."Year", one.section, one.office_code
  FROM numbers one JOIN numbers other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code
    AND other.question = one.question AND other."Year" = one."Year" - 2
  -- Machines, places and precincts often stay the same.
  WHERE one.number >= 20 AND other.number >= 20
    AND one.section NOT IN ('precinct', 'pollplace', 'pworker', 'scanner', 'bmd', 'drevvpat', 'drenovvpat', 'lever', 'punchcard', 'handcount', 'epb', 'dropbox')
  GROUP BY one."State_Abbr", one."Year", one.section, one.office_code
  HAVING count(*) >= 4 AND count(*) = count(CASE WHEN one.number = other.number THEN 1 END)
),
usual AS (
  SELECT "State_Abbr", office_code, question, median(number) AS number
  FROM numbers WHERE number > 0 GROUP BY "State_Abbr", office_code, question HAVING count(*) >= 4 AND median(number) >= 2000
),
-- A new way to register starts small, so at most one year may be far below the usual number.
steady AS (
  SELECT usual."State_Abbr", usual.office_code, usual.question, usual.number
  FROM usual JOIN numbers ON numbers."State_Abbr" = usual."State_Abbr" AND numbers.office_code = usual.office_code AND numbers.question = usual.question
  WHERE numbers.number > 0
  GROUP BY usual."State_Abbr", usual.office_code, usual.question, usual.number HAVING count(CASE WHEN 20 * numbers.number < usual.number THEN 1 END) <= 1
),
-- A copy of another question's number in every office. Other states show whether two questions are the same by nature.
countable AS (
  SELECT "State_Abbr", "Year", office_code, question, section, number FROM numbers
  WHERE number > 0 AND question NOT LIKE '%_oth%' AND "Year" >= 2006 AND question <> 'pworker_ed'
    AND (section IN ('reg', 'regnew', 'regdup', 'regrej', 'regtot', 'remov', 'confnotc', 'pworker', 'pollplace', 'trans', 'retrn') OR question = 'turnout_uocava')
),
pairs AS (
  SELECT one."State_Abbr", one."Year", one.question, other.question AS other_question, count(*) AS offices,
    count(CASE WHEN one.number = other.number THEN 1 END) AS same_offices, count(CASE WHEN one.number = other.number AND one.number >= 20 THEN 1 END) AS large_offices
  FROM countable one JOIN countable other ON other."State_Abbr" = one."State_Abbr" AND other."Year" = one."Year" AND other.office_code = one.office_code
    AND other.question > one.question
  -- One section has parts and totals, which can be equal. New and all forms are equal where a state counts only new ones.
  WHERE (one.section <> other.section OR one.question IN ('reg_dup', 'pworker_41to60', 'pworker_ev'))
    AND NOT (one.section IN ('regnew', 'regdup', 'regrej') AND other.section = 'regtot') AND NOT (one.section = 'reg' AND one.question IN ('reg_rej', 'reg_prereg'))
    AND NOT (one.section = 'pollplace' AND other.section = 'pollplace')
    AND (one.section NOT IN ('trans', 'retrn') OR (one.question IN ('retrn_tot', 'retrn_oc') AND other.question = replace(one.question, 'retrn', 'trans'))
      OR (one.question = 'trans_tot' AND other.question = 'turnout_uocava'))
    AND (one.question = 'trans_tot' OR other.question <> 'turnout_uocava')
  GROUP BY one."State_Abbr", one."Year", one.question, other.question HAVING count(*) >= 8
),
rare AS (
  SELECT question, other_question FROM pairs GROUP BY question, other_question
  HAVING count(CASE WHEN 20 * same_offices >= 19 * offices AND large_offices >= 5 THEN 1 END) <= 5 AND count(*) >= 10
),
-- The sources of the registration forms, next to the total they belong to.
sources AS (
  SELECT total."State_Abbr", total."Year", total.office_code, total.question, max(total.number) AS number, sum(part.number) AS parts, count(*) AS answers
  FROM numbers total JOIN numbers part ON part.eavs_row_id = total.eavs_row_id AND total.question = replace(replace(replace(replace(part.section,
    'regtot', 'reg_tot'), 'regnew', 'reg_valid'), 'regdup', 'reg_dup'), 'regrej', 'reg_rej')
  WHERE part.section IN ('regtot', 'regnew', 'regdup', 'regrej') AND total.number > 0
  GROUP BY total."State_Abbr", total."Year", total.office_code, total.question
),
mail_ballots AS (
  SELECT "State_Abbr", "Year", eavs_row_id, max(CASE WHEN question = 'mail_rej_tot' THEN number END) AS rejected,
    max(CASE WHEN question = 'mail_ret' THEN number END) - max(CASE WHEN question = 'mail_count' THEN number END) AS not_counted,
    max(CASE WHEN question = 'mail_trans_tot' THEN number END) - max(CASE WHEN question = 'mail_count' THEN number END) AS sent_not_counted,
    coalesce(max(CASE WHEN question = 'mail_undel' THEN number END), 0) + coalesce(max(CASE WHEN question = 'mail_spoil' THEN number END), 0) AS never_votes
  FROM numbers WHERE question IN ('mail_rej_tot', 'mail_ret', 'mail_count', 'mail_trans_tot', 'mail_undel', 'mail_spoil')
  GROUP BY "State_Abbr", "Year", eavs_row_id
),
registered AS (
  SELECT total."State_Abbr", total."Year", total.number, active.number AS active
  FROM numbers total JOIN numbers active ON active.eavs_row_id = total.eavs_row_id AND active.question = 'regist_actv'
    JOIN numbers inactive ON inactive.eavs_row_id = total.eavs_row_id AND inactive.question = 'regist_inctv'
  WHERE total.question = 'regist_tot' AND inactive.number >= 20 AND 50 * inactive.number >= total.number
),
-- One line of the list can stand for several questions, such as the ballots of military voters and of voters abroad.
limits AS (
  SELECT asked.question, regexp_replace(asked.question, concat('^', list.question, '$'), list.limit_question) AS limit_question,
    regexp_replace(asked.question, concat('^', list.question, '$'), list.with_question) AS with_question
  FROM survey_limits list JOIN (SELECT DISTINCT question FROM survey_unmarked_numbers) AS asked ON regexp_like(asked.question, concat('^', list.question, '$'))
),
-- Each question over the whole country, for every registered voter of the offices that answered it.
country AS (
  SELECT numbers.question, numbers."Year", sum(numbers.number) AS number, sum(voters.number) AS voters, sum(numbers.number) / sum(voters.number) AS share
  FROM numbers JOIN numbers voters ON voters.eavs_row_id = numbers.eavs_row_id AND voters.question = 'regist_tot'
  WHERE voters.number > 0 AND numbers.question NOT LIKE '%_oth%' GROUP BY numbers.question, numbers."Year"
  -- A question that is answered with yes or no holds only 1 and 0.
  HAVING max(numbers.number) > 5
),
readings AS (
  SELECT 'zeros_left_out' AS reading, 'all' AS list, one."State_Abbr", one."Year", one.zeros AS found,
    CAST(median(CAST(other.zeros AS DOUBLE) / other.numbers) * one.numbers AS BIGINT) AS compared_with
  FROM zeros one JOIN zeros other ON other."State_Abbr" = one."State_Abbr" AND other."Year" <> one."Year"
  GROUP BY one."State_Abbr", one."Year", one.zeros, one.numbers
  HAVING median(CAST(other.zeros AS DOUBLE) / other.numbers) >= 0.05 AND CAST(one.zeros AS DOUBLE) / one.numbers < median(CAST(other.zeros AS DOUBLE) / other.numbers) / 5
  UNION ALL
  -- Per-list zeros dropped to blanks: active non-other parts exist in >= 3 and >= 10% of positive-total sibling offices,
  -- zero-rate drops > 5x below >= 3 other cycles (>= 25% median), and >= 10 offices (>= 50%) force blank active parts to zero.
  SELECT 'zeros_left_out', replace(concat(one.total, '_', one.list), ' ', '_'), one."State_Abbr", one."Year",
    CAST(one.zeros AS BIGINT), CAST(median(other.zero_rate) * one.cells AS BIGINT)
  FROM list_zeros one JOIN list_zeros other
    ON other."State_Abbr" = one."State_Abbr" AND other.total = one.total AND other.list = one.list AND other."Year" <> one."Year"
  WHERE one.offices >= 10 AND one.forced_zero_offices >= 10 AND 2 * one.forced_zero_offices >= one.offices
  GROUP BY one."State_Abbr", one."Year", one.total, one.list, one.zeros, one.cells, one.zero_rate
  HAVING count(DISTINCT other."Year") >= 3 AND median(other.zero_rate) >= 0.25 AND one.zero_rate < median(other.zero_rate) / 5
  UNION ALL
  -- Exact statewide additive double-count (|A - B - C| <= 1 on C >= 5 across >= 5 offices and >= 50% of eligible offices).
  SELECT 'state_exact_double_count', list, "State_Abbr", "Year",
    CAST(count(CASE WHEN abs(diff - extra) <= 1 THEN 1 END) AS BIGINT), CAST(count(*) AS BIGINT)
  FROM double_count_checks
  GROUP BY list, "State_Abbr", "Year"
  HAVING count(*) >= 5 AND count(CASE WHEN abs(diff - extra) <= 1 THEN 1 END) >= 5
    AND 2 * count(CASE WHEN abs(diff - extra) <= 1 THEN 1 END) >= count(*)
  UNION ALL
  SELECT 'overseas_voters_of_another_year', 'turnout_uocava', other."State_Abbr", other."Year", max(other.offices), max(coalesce(own.offices, 0))
  FROM overseas other LEFT JOIN overseas own ON own."State_Abbr" = other."State_Abbr" AND own."Year" = other."Year" AND own.other_year = own."Year"
  WHERE other.other_year <> other."Year" AND other.offices >= 8 AND other.offices > coalesce(own.offices, 0)
  GROUP BY other."State_Abbr", other."Year"
  UNION ALL
  SELECT 'filed_again', section, "State_Abbr", "Year", count(*), 0
  FROM again GROUP BY section, "State_Abbr", "Year" HAVING count(*) >= 3
  UNION ALL
  SELECT 'in_thousands', numbers.question, numbers."State_Abbr", numbers."Year", count(CASE WHEN 300 * numbers.number < steady.number THEN 1 END), count(*)
  FROM steady JOIN numbers ON numbers."State_Abbr" = steady."State_Abbr" AND numbers.office_code = steady.office_code AND numbers.question = steady.question
  WHERE numbers.number > 0
  GROUP BY numbers.question, numbers."State_Abbr", numbers."Year"
  HAVING count(*) >= 5 AND 5 * count(CASE WHEN 300 * numbers.number < steady.number THEN 1 END) >= 4 * count(*)
  UNION ALL
  SELECT 'same_as_another_question', concat(pairs.question, '_and_', pairs.other_question), "State_Abbr", "Year", same_offices, offices
  FROM pairs JOIN rare ON rare.question = pairs.question AND rare.other_question = pairs.other_question
  WHERE 20 * same_offices >= 19 * offices AND large_offices >= 5
  UNION ALL
  SELECT 'sources_far_from_total', question, "State_Abbr", "Year", CAST(sum(parts) AS BIGINT), CAST(sum(number) AS BIGINT)
  FROM sources WHERE "Year" >= 2008
  GROUP BY question, "State_Abbr", "Year"
  HAVING count(*) >= 8 AND ((sum(parts) >= 3000 AND 5 * count(CASE WHEN 10 * parts > 13 * number + 100 THEN 1 END) > 3 * count(*))
    OR (question <> 'reg_tot' AND avg(answers) >= 4 AND sum(number) >= 3000 AND 5 * sum(parts) < sum(number)))
  UNION ALL
  -- All offices together have more than another answer allows, or most offices do and all together at least a fiftieth more.
  SELECT 'above_its_limit', concat(part.question, '_and_', limits.limit_question), part."State_Abbr", part."Year",
    CAST(sum(part.number + coalesce(added.number, 0)) AS BIGINT), CAST(sum(allowed.number + greatest(coalesce(write_in.number, 0), coalesce(arrived.number, 0))) AS BIGINT)
  FROM limits JOIN numbers part ON part.question = limits.question
  JOIN numbers allowed ON allowed.eavs_row_id = part.eavs_row_id AND allowed.question = limits.limit_question
  LEFT JOIN numbers write_in ON write_in.eavs_row_id = part.eavs_row_id AND write_in.question = 'fwab_count_tot' AND part.question IN ('turnout_uocava', 'count_tot', 'count_us', 'count_oc', 'rej_tot', 'rej_us', 'rej_oc')
  -- Someone whose write-in ballot arrived has voted, whether or not the ballot was counted.
  LEFT JOIN numbers arrived ON arrived.eavs_row_id = part.eavs_row_id AND arrived.question = 'fwab_rec_tot' AND part.question = 'turnout_uocava'
  LEFT JOIN numbers added ON added.eavs_row_id = part.eavs_row_id AND added.question = limits.with_question
  WHERE allowed.number > 0 OR part."Year" >= 2008
  GROUP BY part.question, limits.limit_question, part."State_Abbr", part."Year"
  HAVING 10 * sum(part.number + coalesce(added.number, 0)) >= 11 * sum(allowed.number + greatest(coalesce(write_in.number, 0), coalesce(arrived.number, 0))) + 1000
    OR (count(*) >= 10 AND 50 * sum(part.number + coalesce(added.number, 0)) >= 51 * sum(allowed.number + greatest(coalesce(write_in.number, 0), coalesce(arrived.number, 0)))
      AND 2 * count(CASE WHEN part.number + coalesce(added.number, 0) > allowed.number + greatest(coalesce(write_in.number, 0), coalesce(arrived.number, 0)) + 2 THEN 1 END) >= count(*))
  UNION ALL
  -- As many mail ballots sent out as came back, next to ballots that never came back.
  SELECT 'sent_without_unreturned', 'mail_trans_tot', sent."State_Abbr", sent."Year", count(CASE WHEN sent.number = back.number THEN 1 END), count(*)
  FROM numbers sent JOIN numbers back ON back.eavs_row_id = sent.eavs_row_id AND back.question = 'mail_ret'
  JOIN numbers missing ON missing.eavs_row_id = sent.eavs_row_id AND missing.question = 'mail_unret'
  WHERE sent.question = 'mail_trans_tot' AND back.number >= 20 AND missing.number > 0
  GROUP BY sent."State_Abbr", sent."Year" HAVING count(CASE WHEN sent.number = back.number THEN 1 END) >= 5 AND 2 * count(CASE WHEN sent.number = back.number THEN 1 END) >= count(*)
  UNION ALL
  -- Every state that leaves inactive voters out of its total must be known: `shared/eavs_regist_tot.json` names them.
  SELECT 'total_without_inactive', 'regist_tot', "State_Abbr", "Year", count(CASE WHEN number = active THEN 1 END), count(*)
  FROM registered GROUP BY "State_Abbr", "Year" HAVING count(*) >= 5 AND 3 * count(CASE WHEN number = active THEN 1 END) >= count(*)
  UNION ALL
  -- Ballots that never came back, could not be delivered or were spoiled are no rejected votes.
  SELECT 'rejected_include_others', 'mail_rej_tot', "State_Abbr", "Year",
    count(CASE WHEN rejected >= 5 AND rejected <> not_counted AND rejected IN (sent_not_counted, not_counted + never_votes) THEN 1 END), count(*)
  FROM mail_ballots WHERE rejected > 0 AND not_counted >= 0
  GROUP BY "State_Abbr", "Year"
  HAVING count(CASE WHEN rejected >= 5 AND rejected <> not_counted AND rejected IN (sent_not_counted, not_counted + never_votes) THEN 1 END) >= 5
    AND 10 * count(CASE WHEN rejected >= 5 AND rejected <> not_counted AND rejected IN (sent_not_counted, not_counted + never_votes) THEN 1 END) >= 3 * count(*)
  UNION ALL
  -- A question whose numbers jump in the whole country at once was filed, or put together, under another question's name.
  SELECT 'country_far_from_other_years', one.question, 'US', one."Year", CAST(one.number AS BIGINT), CAST(median(other.share) * one.voters AS BIGINT)
  FROM country one JOIN country other ON other.question = one.question AND other."Year" <> one."Year"
  WHERE one.number >= 1000 GROUP BY one.question, one."Year", one.number, one.voters, one.share
  HAVING count(*) >= 4 AND one.share > 20 * median(other.share)
  UNION ALL
  -- Nearly every office has the same number of poll workers for each precinct.
  SELECT 'poll_workers_worked_out', 'pworker_tot', "State_Abbr", "Year", max(offices), sum(offices)
  FROM (
    SELECT workers."State_Abbr", workers."Year", workers.number / precincts.number AS each_precinct, count(*) AS offices
    FROM numbers workers JOIN numbers precincts ON precincts.eavs_row_id = workers.eavs_row_id AND precincts.question = 'precinct_tot'
    WHERE workers.question = 'pworker_tot' AND workers.number > 0 AND precincts.number >= 3
    GROUP BY workers."State_Abbr", workers."Year", workers.number / precincts.number
  ) AS ratio
  GROUP BY "State_Abbr", "Year" HAVING sum(offices) >= 15 AND 10 * max(offices) >= 9 * sum(offices)
)
SELECT reading, list, "State_Abbr", "Year", found, compared_with,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('fits_its_year.', readings.reading, '.', readings.list) AND answer."State_Abbr" = readings."State_Abbr"
      AND answer.years = CAST(readings."Year" AS VARCHAR)
  ) AS answered
FROM readings
