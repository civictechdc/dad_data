-- States whose numbers as a whole can't be that year's. Each reading counts the offices, or the zeros, that show it.
-- Structured for DataFusion's 4 GB FairSpillPool inside the 74-step survey.yml DAG: single-pass narrow office rollups
-- replace 8x wide CTE inlining, active_parts/pairs/list_zeros avoid duplicate multi-million-row CTE expansion, small
-- lookup/filter tables sit on hash-join build sides (`RIGHT JOIN` / narrow build CTEs), and leave-one-out medians run
-- in single-pass windows on compact aggregates.
WITH numbers AS (
  SELECT eavs_row_id, question, section, "Year", "State_Abbr", office_code, number
  FROM survey_unmarked_numbers
),
zeros AS (
  SELECT "State_Abbr", "Year", count(*) AS numbers, count(CASE WHEN number = 0 THEN 1 END) AS zeros,
    CAST(count(CASE WHEN number = 0 THEN 1 END) AS DOUBLE) / count(*) AS zero_rate
  FROM numbers WHERE "Year" >= 2008 GROUP BY "State_Abbr", "Year" HAVING count(*) >= 100
),
zeros_ranked AS (
  SELECT "State_Abbr", "Year", numbers, zeros, zero_rate,
    CAST(row_number() OVER (PARTITION BY "State_Abbr" ORDER BY zero_rate, "Year") AS BIGINT) AS rn,
    CAST(count(*) OVER (PARTITION BY "State_Abbr") AS BIGINT) AS n_years
  FROM zeros
),
zeros_bounds AS (
  SELECT "State_Abbr", "Year", numbers, zeros, zero_rate, rn,
    CAST(floor(n_years / 2.0) AS BIGINT) AS lo,
    CAST(floor((n_years - 1) / 2.0) AS BIGINT) + 1 AS hi
  FROM zeros_ranked WHERE n_years >= 2
),
zeros_loo AS (
  SELECT "State_Abbr", "Year", numbers, zeros, zero_rate,
    (
      (CASE WHEN lo >= rn THEN max(CASE WHEN rn = lo + 1 THEN zero_rate END) OVER (PARTITION BY "State_Abbr")
            ELSE max(CASE WHEN rn = lo THEN zero_rate END) OVER (PARTITION BY "State_Abbr") END)
      + (CASE WHEN hi >= rn THEN max(CASE WHEN rn = hi + 1 THEN zero_rate END) OVER (PARTITION BY "State_Abbr")
            ELSE max(CASE WHEN rn = hi THEN zero_rate END) OVER (PARTITION BY "State_Abbr") END)
    ) / 2.0 AS other_med
  FROM zeros_bounds
),
-- Per-list zero tracking over additive lists (excluding *_oth* and pre-2008).
-- A part is considered active only when >= 3 and >= 10% of offices with total > 0 report >= 1 in that state-year,
-- preventing stray positive cells next to -88/-77 valid skips from falsely tripping zeros_left_out.
list_defs AS (
  SELECT total, list, question,
    TRY_CAST(first_year AS BIGINT) AS first_year,
    TRY_CAST(last_year AS BIGINT) AS last_year,
    NOT regexp_like(question, '_oth[0-9]*$') AS non_oth
  FROM survey_lists WHERE adds_up
),
list_tot_raw AS (
  SELECT t.eavs_row_id, t."State_Abbr", t."Year", t.question AS total, t.number AS total_num
  FROM (SELECT DISTINCT total FROM list_defs) dt
  JOIN numbers t ON t.question = dt.total
  WHERE t."Year" >= 2008 AND t.number > 0
),
list_state_offices AS (
  SELECT "State_Abbr", "Year", total, count(*) AS pos_total_offices
  FROM list_tot_raw
  GROUP BY "State_Abbr", "Year", total
),
active_parts_raw AS (
  SELECT g."State_Abbr", g."Year", g.total, g.list, g.question, lso.pos_total_offices
  FROM (
    SELECT t."State_Abbr", t."Year", part.total, part.list, part.question, count(*) AS pos_part_offices
    FROM (SELECT eavs_row_id, "State_Abbr", "Year", total FROM list_tot_raw) t
    JOIN (
      SELECT p.eavs_row_id, d.total, d.list, d.question
      FROM list_defs d
      JOIN numbers p ON p.question = d.question
      WHERE p."Year" >= 2008 AND p.number >= 1 AND d.non_oth
        AND (d.first_year IS NULL OR p."Year" >= d.first_year)
        AND (d.last_year IS NULL OR p."Year" <= d.last_year)
    ) part ON part.eavs_row_id = t.eavs_row_id AND part.total = t.total
    GROUP BY t."State_Abbr", t."Year", part.total, part.list, part.question
    HAVING count(*) >= 3
  ) g
  JOIN list_state_offices lso
    ON lso."State_Abbr" = g."State_Abbr" AND lso."Year" = g."Year" AND lso.total = g.total
  WHERE 10 * g.pos_part_offices >= lso.pos_total_offices
),
active_parts AS (
  SELECT "State_Abbr", "Year", total, list, question, pos_total_offices, active_parts_count
  FROM (
    SELECT "State_Abbr", "Year", total, list, question, pos_total_offices,
      CAST(count(*) OVER (PARTITION BY "State_Abbr", "Year", total, list) AS BIGINT) AS active_parts_count
    FROM active_parts_raw
  ) ap
  WHERE active_parts_count >= 2
),
list_office_agg AS (
  SELECT lp."State_Abbr", lp."Year", lp.total, lp.list, lp.eavs_row_id, lp.total_num,
    sum(lp.number) AS all_sum,
    count(CASE WHEN ap.question IS NOT NULL AND lp.number = 0 THEN 1 END) AS zeros,
    count(ap.question) AS active_filled,
    max(ap.pos_total_offices) AS pos_total_offices,
    max(ap.active_parts_count) AS active_parts_count
  FROM active_parts ap
  RIGHT JOIN (
    SELECT t.eavs_row_id, t."State_Abbr", t."Year", p.total, p.list, t.total_num, p.question, p.number
    FROM list_tot_raw t
    JOIN (
      SELECT p.eavs_row_id, d.total, d.list, d.question, p.number
      FROM list_defs d
      JOIN numbers p ON p.question = d.question
      WHERE p."Year" >= 2008
        AND (d.first_year IS NULL OR p."Year" >= d.first_year)
        AND (d.last_year IS NULL OR p."Year" <= d.last_year)
    ) p ON p.eavs_row_id = t.eavs_row_id AND p.total = t.total
  ) lp ON ap."State_Abbr" = lp."State_Abbr" AND ap."Year" = lp."Year"
    AND ap.total = lp.total AND ap.list = lp.list AND ap.question = lp.question
  GROUP BY lp."State_Abbr", lp."Year", lp.total, lp.list, lp.eavs_row_id, lp.total_num
),
list_zeros AS (
  SELECT "State_Abbr", "Year", total, list,
    max(pos_total_offices) AS offices,
    CAST(coalesce(sum(zeros), 0) AS BIGINT) AS zeros,
    max(pos_total_offices) * max(active_parts_count) AS cells,
    CAST(coalesce(sum(zeros), 0) AS DOUBLE) / (max(pos_total_offices) * max(active_parts_count)) AS zero_rate,
    count(CASE WHEN all_sum = total_num AND (active_filled = 0 OR active_filled < active_parts_count) THEN 1 END) AS forced_zero_offices
  FROM list_office_agg
  GROUP BY "State_Abbr", "Year", total, list
  HAVING max(active_parts_count) IS NOT NULL
),
list_zeros_ranked AS (
  SELECT "State_Abbr", "Year", total, list, offices, zeros, cells, zero_rate, forced_zero_offices,
    CAST(row_number() OVER (PARTITION BY "State_Abbr", total, list ORDER BY zero_rate, "Year") AS BIGINT) AS rn,
    CAST(count(*) OVER (PARTITION BY "State_Abbr", total, list) AS BIGINT) AS n_years
  FROM list_zeros
),
list_zeros_bounds AS (
  SELECT "State_Abbr", "Year", total, list, offices, zeros, cells, zero_rate, forced_zero_offices, rn,
    CAST(floor(n_years / 2.0) AS BIGINT) AS lo,
    CAST(floor((n_years - 1) / 2.0) AS BIGINT) + 1 AS hi
  FROM list_zeros_ranked WHERE n_years >= 4
),
list_zeros_loo AS (
  SELECT "State_Abbr", "Year", total, list, offices, zeros, cells, zero_rate, forced_zero_offices,
    (
      (CASE WHEN lo >= rn THEN max(CASE WHEN rn = lo + 1 THEN zero_rate END) OVER (PARTITION BY "State_Abbr", total, list)
            ELSE max(CASE WHEN rn = lo THEN zero_rate END) OVER (PARTITION BY "State_Abbr", total, list) END)
      + (CASE WHEN hi >= rn THEN max(CASE WHEN rn = hi + 1 THEN zero_rate END) OVER (PARTITION BY "State_Abbr", total, list)
            ELSE max(CASE WHEN rn = hi THEN zero_rate END) OVER (PARTITION BY "State_Abbr", total, list) END)
    ) / 2.0 AS other_med
  FROM list_zeros_bounds
),
-- Narrow single-pass per-office mail rollup (11 accumulators) feeding 4 mail double-count checks,
-- sent_without_unreturned, and rejected_include_others without 8x wide CTE inlining or self-joins.
mail_office AS (
  SELECT "State_Abbr", "Year", eavs_row_id,
    max(CASE WHEN question = 'mail_trans_tot' THEN number END) AS mail_trans_tot,
    max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_ret,
    coalesce(sum(CASE WHEN question IN ('mail_undel', 'mail_spoil') THEN number END), 0) AS never_votes,
    max(CASE WHEN question = 'mail_unret' THEN number END) AS mail_unret,
    coalesce(sum(CASE WHEN question IN ('mail_inperprov', 'mail_oth1', 'mail_oth2', 'mail_oth3') THEN number END), 0) AS mail_other_parts,
    max(CASE WHEN question = 'mail_count' THEN number END) AS mail_count,
    max(CASE WHEN question = 'mail_rej_tot' THEN number END) AS mail_rej_tot,
    max(CASE WHEN question = 'trans_tot' THEN number END) AS trans_tot,
    max(CASE WHEN question = 'retrn_tot' THEN number END) AS retrn_tot,
    max(CASE WHEN question = 'count_tot' THEN number END) AS count_tot,
    max(CASE WHEN question = 'turnout_mail' THEN number END) AS turnout_mail
  FROM numbers
  WHERE question IN (
    'mail_trans_tot', 'mail_ret', 'mail_undel', 'mail_spoil', 'mail_inperprov', 'mail_unret',
    'mail_oth1', 'mail_oth2', 'mail_oth3', 'mail_count', 'mail_rej_tot',
    'trans_tot', 'retrn_tot', 'count_tot', 'turnout_mail'
  )
  GROUP BY "State_Abbr", "Year", eavs_row_id
),
mail_state AS (
  SELECT "State_Abbr", "Year",
    count(CASE WHEN mail_trans_tot IS NOT NULL AND mail_ret IS NOT NULL AND trans_tot >= 5 THEN 1 END) AS e1,
    count(CASE WHEN mail_trans_tot IS NOT NULL AND mail_ret IS NOT NULL AND trans_tot >= 5
      AND abs((mail_trans_tot - (mail_ret + never_votes + coalesce(mail_unret, 0) + mail_other_parts)) - trans_tot) <= 1 THEN 1 END) AS h1,
    count(CASE WHEN mail_ret IS NOT NULL AND mail_count IS NOT NULL AND mail_rej_tot IS NOT NULL AND retrn_tot >= 5 THEN 1 END) AS e2,
    count(CASE WHEN mail_ret IS NOT NULL AND mail_count IS NOT NULL AND mail_rej_tot IS NOT NULL AND retrn_tot >= 5
      AND abs((mail_ret - (mail_count + mail_rej_tot)) - retrn_tot) <= 1 THEN 1 END) AS h2,
    count(CASE WHEN mail_count IS NOT NULL AND turnout_mail IS NOT NULL AND count_tot >= 5 THEN 1 END) AS e3,
    count(CASE WHEN mail_count IS NOT NULL AND turnout_mail IS NOT NULL AND count_tot >= 5
      AND abs((mail_count - turnout_mail) - count_tot) <= 1 THEN 1 END) AS h3,
    count(CASE WHEN mail_count IS NOT NULL AND turnout_mail IS NOT NULL AND count_tot >= 5
      AND abs((turnout_mail - mail_count) - count_tot) <= 1 THEN 1 END) AS h4,
    count(CASE WHEN mail_trans_tot IS NOT NULL AND mail_ret >= 20 AND mail_unret > 0 THEN 1 END) AS e5,
    count(CASE WHEN mail_trans_tot IS NOT NULL AND mail_ret >= 20 AND mail_unret > 0 AND mail_trans_tot = mail_ret THEN 1 END) AS h5,
    count(CASE WHEN mail_rej_tot > 0 AND mail_ret - mail_count >= 0 THEN 1 END) AS e6,
    count(CASE WHEN mail_rej_tot > 0 AND mail_ret - mail_count >= 0 AND mail_rej_tot >= 5
      AND mail_rej_tot <> (mail_ret - mail_count)
      AND mail_rej_tot IN (mail_trans_tot - mail_count, (mail_ret - mail_count) + never_votes) THEN 1 END) AS h6
  FROM mail_office
  GROUP BY "State_Abbr", "Year"
),
-- Narrow single-pass per-office turnout rollup (7 accumulators) feeding all 4 ways_minus_turnout double-count checks.
turnout_office AS (
  SELECT "State_Abbr", "Year", eavs_row_id,
    max(CASE WHEN question = 'turnout_tot' THEN number END) AS turnout_tot,
    max(CASE WHEN question = 'turnout_ed' THEN number END) AS turnout_ed,
    max(CASE WHEN question = 'turnout_ev' THEN number END) AS turnout_ev,
    max(CASE WHEN question = 'turnout_uocava' THEN number END) AS turnout_uocava,
    max(CASE WHEN question = 'turnout_prov' THEN number END) AS turnout_prov,
    max(CASE WHEN question = 'count_tot' THEN number END) AS count_tot,
    coalesce(sum(CASE WHEN question IN ('turnout_mail', 'turnout_oth') THEN number END), 0) AS turnout_other_ways
  FROM numbers
  WHERE question IN ('turnout_tot', 'turnout_ed', 'turnout_ev', 'turnout_mail', 'turnout_uocava', 'turnout_prov', 'turnout_oth', 'count_tot')
  GROUP BY "State_Abbr", "Year", eavs_row_id
),
turnout_state AS (
  SELECT "State_Abbr", "Year",
    count(CASE WHEN turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND turnout_uocava >= 5 THEN 1 END) AS e1,
    count(CASE WHEN turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND turnout_uocava >= 5
      AND abs(((turnout_ed + coalesce(turnout_ev, 0) + coalesce(turnout_uocava, 0) + coalesce(turnout_prov, 0) + turnout_other_ways) - turnout_tot) - turnout_uocava) <= 1 THEN 1 END) AS h1,
    count(CASE WHEN turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND count_tot >= 5 THEN 1 END) AS e2,
    count(CASE WHEN turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND count_tot >= 5
      AND abs(((turnout_ed + coalesce(turnout_ev, 0) + coalesce(turnout_uocava, 0) + coalesce(turnout_prov, 0) + turnout_other_ways) - turnout_tot) - count_tot) <= 1 THEN 1 END) AS h2,
    count(CASE WHEN turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND turnout_prov >= 5 THEN 1 END) AS e3,
    count(CASE WHEN turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND turnout_prov >= 5
      AND abs(((turnout_ed + coalesce(turnout_ev, 0) + coalesce(turnout_uocava, 0) + coalesce(turnout_prov, 0) + turnout_other_ways) - turnout_tot) - turnout_prov) <= 1 THEN 1 END) AS h3,
    count(CASE WHEN turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND turnout_ev >= 5 THEN 1 END) AS e4,
    count(CASE WHEN turnout_ed IS NOT NULL AND turnout_tot IS NOT NULL AND turnout_ev >= 5
      AND abs(((turnout_ed + coalesce(turnout_ev, 0) + coalesce(turnout_uocava, 0) + coalesce(turnout_prov, 0) + turnout_other_ways) - turnout_tot) - turnout_ev) <= 1 THEN 1 END) AS h4
  FROM turnout_office
  GROUP BY "State_Abbr", "Year"
),
-- Military and overseas voters appear twice: as ballots counted and as a way of voting.
overseas AS (
  SELECT one."State_Abbr", one."Year", other."Year" AS other_year, count(*) AS offices
  FROM (SELECT "State_Abbr", "Year", office_code, number FROM numbers WHERE question = 'turnout_uocava' AND number >= 10) one
  JOIN (SELECT "State_Abbr", "Year", office_code, number FROM numbers WHERE question = 'count_tot' AND number >= 10) other
    ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code AND other.number = one.number
  GROUP BY one."State_Abbr", one."Year", other."Year"
),
again AS (
  SELECT one."State_Abbr", one."Year", one.section, one.office_code
  FROM (
    SELECT "State_Abbr", "Year", section, office_code, question, number
    FROM numbers
    -- Machines, places and precincts often stay the same.
    WHERE number >= 20
      AND section NOT IN ('precinct', 'pollplace', 'pworker', 'scanner', 'bmd', 'drevvpat', 'drenovvpat', 'lever', 'punchcard', 'handcount', 'epb', 'dropbox')
  ) one
  JOIN (
    SELECT "State_Abbr", "Year", office_code, question, number
    FROM numbers
    WHERE number >= 20
      AND section NOT IN ('precinct', 'pollplace', 'pworker', 'scanner', 'bmd', 'drevvpat', 'drenovvpat', 'lever', 'punchcard', 'handcount', 'epb', 'dropbox')
  ) other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code
    AND other.question = one.question AND other."Year" = one."Year" - 2
  GROUP BY one."State_Abbr", one."Year", one.section, one.office_code
  HAVING count(*) >= 4 AND count(*) = count(CASE WHEN one.number = other.number THEN 1 END)
),
-- Pre-filter series that can possibly reach median >= 2000 (necessary condition: at least half of positive values >= 2000),
-- then compute exact window-rank median and steady filter (at most one year far below usual) in one spillable pass.
big_series AS (
  SELECT "State_Abbr", office_code, question, count(*) AS cnt
  FROM numbers
  WHERE number > 0
  GROUP BY "State_Abbr", office_code, question
  HAVING count(*) >= 4 AND 2 * count(CASE WHEN number >= 2000 THEN 1 END) >= count(*)
),
big_ranked AS (
  SELECT n."State_Abbr", n."Year", n.office_code, n.question, n.number, b.cnt,
    CAST(row_number() OVER (PARTITION BY n."State_Abbr", n.office_code, n.question ORDER BY n.number) AS BIGINT) AS rn
  FROM big_series b
  JOIN numbers n ON n."State_Abbr" = b."State_Abbr" AND n.office_code = b.office_code AND n.question = b.question
  WHERE n.number > 0
),
big_with_med AS (
  SELECT "State_Abbr", "Year", office_code, question, number,
    avg(CASE WHEN rn = CAST(floor((cnt + 1) / 2.0) AS BIGINT) OR rn = CAST(floor((cnt + 2) / 2.0) AS BIGINT) THEN number END)
      OVER (PARTITION BY "State_Abbr", office_code, question) AS med
  FROM big_ranked
),
big_steady AS (
  SELECT "State_Abbr", "Year", question, number, med,
    count(CASE WHEN 20 * number < med THEN 1 END) OVER (PARTITION BY "State_Abbr", office_code, question) AS low_cnt
  FROM big_with_med
  WHERE med >= 2000
),
-- A copy of another question's number in every office. Other states show whether two questions are the same by nature.
countable_one AS (
  SELECT "State_Abbr", "Year", office_code, question, section, number FROM numbers
  WHERE number > 0 AND NOT regexp_like(question, '_oth') AND "Year" >= 2006
    AND question NOT IN ('pworker_ed', 'reg_rej', 'reg_prereg', 'turnout_uocava')
    AND (section IN ('reg', 'regnew', 'regdup', 'regrej', 'regtot', 'remov', 'confnotc', 'pworker', 'pollplace')
      OR question IN ('retrn_tot', 'retrn_oc', 'trans_tot'))
),
countable_other AS (
  SELECT "State_Abbr", "Year", office_code, question, section, number FROM numbers
  WHERE number > 0 AND NOT regexp_like(question, '_oth') AND "Year" >= 2006 AND question <> 'pworker_ed'
    AND (section IN ('reg', 'regnew', 'regdup', 'regrej', 'regtot', 'remov', 'confnotc', 'pworker', 'pollplace', 'trans', 'retrn') OR question = 'turnout_uocava')
),
pairs AS (
  SELECT one."State_Abbr", one."Year", one.question, other.question AS other_question, count(*) AS offices,
    count(CASE WHEN one.number = other.number THEN 1 END) AS same_offices,
    count(CASE WHEN one.number = other.number AND one.number >= 20 THEN 1 END) AS large_offices
  FROM countable_one one JOIN countable_other other
    ON other."State_Abbr" = one."State_Abbr" AND other."Year" = one."Year" AND other.office_code = one.office_code
    AND other.question > one.question
  -- One section has parts and totals, which can be equal. New and all forms are equal where a state counts only new ones.
  WHERE (one.section <> other.section OR one.question IN ('reg_dup', 'pworker_41to60', 'pworker_ev'))
    AND NOT (one.section IN ('regnew', 'regdup', 'regrej') AND other.section = 'regtot')
    AND NOT (one.section = 'pollplace' AND other.section = 'pollplace')
    AND (one.section NOT IN ('trans', 'retrn') OR (one.question IN ('retrn_tot', 'retrn_oc') AND other.question = replace(one.question, 'retrn', 'trans'))
      OR (one.question = 'trans_tot' AND other.question = 'turnout_uocava'))
    AND (one.question = 'trans_tot' OR other.question <> 'turnout_uocava')
  GROUP BY one."State_Abbr", one."Year", one.question, other.question HAVING count(*) >= 8
),
pairs_scored AS (
  SELECT "State_Abbr", "Year", question, other_question, same_offices, offices, large_offices,
    count(*) OVER (PARTITION BY question, other_question) AS pair_states,
    count(CASE WHEN 20 * same_offices >= 19 * offices AND large_offices >= 5 THEN 1 END) OVER (PARTITION BY question, other_question) AS matching_states
  FROM pairs
),
-- The sources of the registration forms, next to the total they belong to.
sources AS (
  SELECT total."State_Abbr", total."Year", total.office_code, total.question, max(total.number) AS number, sum(part.number) AS parts, count(*) AS answers
  FROM (
    SELECT eavs_row_id, "State_Abbr", "Year", office_code, question, number
    FROM numbers
    WHERE "Year" >= 2008 AND number > 0 AND question IN ('reg_tot', 'reg_valid', 'reg_dup', 'reg_rej')
  ) total
  JOIN (
    SELECT eavs_row_id,
      replace(replace(replace(replace(section, 'regtot', 'reg_tot'), 'regnew', 'reg_valid'), 'regdup', 'reg_dup'), 'regrej', 'reg_rej') AS total_question,
      number
    FROM numbers
    WHERE "Year" >= 2008 AND section IN ('regtot', 'regnew', 'regdup', 'regrej')
  ) part ON part.eavs_row_id = total.eavs_row_id AND part.total_question = total.question
  GROUP BY total."State_Abbr", total."Year", total.office_code, total.question
),
registered AS (
  SELECT "State_Abbr", "Year",
    max(CASE WHEN question = 'regist_tot' THEN number END) AS number,
    max(CASE WHEN question = 'regist_actv' THEN number END) AS active
  FROM numbers
  WHERE question IN ('regist_tot', 'regist_actv', 'regist_inctv')
  GROUP BY "State_Abbr", "Year", eavs_row_id
  HAVING max(CASE WHEN question = 'regist_tot' THEN number END) IS NOT NULL
    AND max(CASE WHEN question = 'regist_actv' THEN number END) IS NOT NULL
    AND max(CASE WHEN question = 'regist_inctv' THEN number END) >= 20
    AND 50 * max(CASE WHEN question = 'regist_inctv' THEN number END) >= max(CASE WHEN question = 'regist_tot' THEN number END)
),
-- One line of the list can stand for several questions, such as the ballots of military voters and of voters abroad.
limits AS (
  SELECT asked.question, regexp_replace(asked.question, concat('^', list.question, '$'), list.limit_question) AS limit_question,
    regexp_replace(asked.question, concat('^', list.question, '$'), list.with_question) AS with_question
  FROM survey_limits list JOIN (SELECT DISTINCT question FROM survey_unmarked_numbers) AS asked ON regexp_like(asked.question, concat('^', list.question, '$'))
),
limit_allowed AS (
  SELECT n.eavs_row_id, n.question, n.number
  FROM (SELECT DISTINCT limit_question FROM limits) lq
  JOIN numbers n ON n.question = lq.limit_question
  WHERE n.number > 0 OR n."Year" >= 2008
),
limit_added AS (
  SELECT n.eavs_row_id, n.question, n.number
  FROM (SELECT DISTINCT with_question FROM limits WHERE with_question IS NOT NULL AND with_question <> '') wq
  JOIN numbers n ON n.question = wq.with_question
),
limit_fwab AS (
  SELECT eavs_row_id,
    max(CASE WHEN question = 'fwab_count_tot' THEN number END) AS fwab_count,
    max(CASE WHEN question = 'fwab_rec_tot' THEN number END) AS fwab_rec,
    max(CASE WHEN question = 'sdr_tot' THEN number END) AS sdr_tot
  FROM numbers
  WHERE question IN ('fwab_count_tot', 'fwab_rec_tot', 'sdr_tot')
  GROUP BY eavs_row_id
),
limit_base AS (
  SELECT part.eavs_row_id, part."State_Abbr", part."Year", part.question, part.limit_question, part.with_question,
    part.number AS part_num, allowed.number AS allowed_num
  FROM limit_allowed allowed
  JOIN (
    SELECT p.eavs_row_id, p."State_Abbr", p."Year", p.question, l.limit_question, l.with_question, p.number
    FROM limits l JOIN numbers p ON p.question = l.question
  ) part ON part.eavs_row_id = allowed.eavs_row_id AND part.limit_question = allowed.question
  WHERE NOT (part.question = 'turnout_tot' AND part.limit_question = 'regist_tot' AND part."State_Abbr" = 'ND')
    -- EAVS 2008 pollplace_tot excluded election offices across several states.
    AND NOT (part.question IN ('pollplace_ed_tot', 'pollplace_ev_tot') AND part.limit_question = 'pollplace_tot' AND part."Year" < 2010)
),
limit_with_fwab AS (
  SELECT b.eavs_row_id, b."State_Abbr", b."Year", b.question, b.limit_question, b.with_question,
    b.part_num,
    b.allowed_num + CASE
      WHEN b.question = 'turnout_uocava' THEN greatest(coalesce(f.fwab_count, 0), coalesce(f.fwab_rec, 0))
      WHEN b.question IN ('count_tot', 'count_us', 'count_oc', 'rej_tot', 'rej_us', 'rej_oc') THEN greatest(coalesce(f.fwab_count, 0), 0)
      WHEN b.question = 'turnout_tot' AND b.limit_question = 'regist_tot' THEN coalesce(f.sdr_tot, 0)
      ELSE 0
    END AS allowed_total
  FROM limit_fwab f
  RIGHT JOIN limit_base b ON f.eavs_row_id = b.eavs_row_id
),
limit_enriched AS (
  SELECT w."State_Abbr", w."Year",
    w.question, w.limit_question,
    w.part_num + coalesce(a.number, 0) AS part_total,
    w.allowed_total
  FROM limit_added a
  RIGHT JOIN limit_with_fwab w ON a.eavs_row_id = w.eavs_row_id AND a.question = w.with_question
),
-- Each question over the whole country, for every voter of the offices that answered it (falling back to turnout_tot for North Dakota).
country AS (
  SELECT n.question, n."Year", sum(n.number) AS number, sum(voters.number) AS voters, sum(n.number) / sum(voters.number) AS share
  FROM (
    SELECT eavs_row_id,
      coalesce(
        max(CASE WHEN question = 'regist_tot' AND number > 0 THEN number END),
        max(CASE WHEN question = 'turnout_tot' AND number > 0 THEN number END)
      ) AS number
    FROM numbers
    WHERE question IN ('regist_tot', 'turnout_tot') AND number > 0
    GROUP BY eavs_row_id
  ) voters
  JOIN numbers n ON n.eavs_row_id = voters.eavs_row_id
  WHERE NOT regexp_like(n.question, '_oth')
  GROUP BY n.question, n."Year"
  -- A question that is answered with yes or no holds only 1 and 0.
  HAVING max(n.number) > 5
),
country_ranked AS (
  SELECT question, "Year", number, voters, share,
    CAST(row_number() OVER (PARTITION BY question ORDER BY share, "Year") AS BIGINT) AS rn,
    CAST(count(*) OVER (PARTITION BY question) AS BIGINT) AS n_years
  FROM country
),
country_bounds AS (
  SELECT question, "Year", number, voters, share, rn,
    CAST(floor(n_years / 2.0) AS BIGINT) AS lo,
    CAST(floor((n_years - 1) / 2.0) AS BIGINT) + 1 AS hi
  FROM country_ranked WHERE n_years >= 5
),
country_loo AS (
  SELECT question, "Year", number, voters, share,
    (
      (CASE WHEN lo >= rn THEN max(CASE WHEN rn = lo + 1 THEN share END) OVER (PARTITION BY question)
            ELSE max(CASE WHEN rn = lo THEN share END) OVER (PARTITION BY question) END)
      + (CASE WHEN hi >= rn THEN max(CASE WHEN rn = hi + 1 THEN share END) OVER (PARTITION BY question)
            ELSE max(CASE WHEN rn = hi THEN share END) OVER (PARTITION BY question) END)
    ) / 2.0 AS other_med
  FROM country_bounds
),
poll_workers AS (
  SELECT "State_Abbr", "Year",
    max(CASE WHEN question = 'pworker_tot' THEN number END) / max(CASE WHEN question = 'precinct_tot' THEN number END) AS each_precinct
  FROM numbers
  WHERE question IN ('pworker_tot', 'precinct_tot')
  GROUP BY "State_Abbr", "Year", eavs_row_id
  HAVING max(CASE WHEN question = 'pworker_tot' THEN number END) > 0
    AND max(CASE WHEN question = 'precinct_tot' THEN number END) >= 3
),
readings AS (
  SELECT 'zeros_left_out' AS reading, 'all' AS list, "State_Abbr", "Year", zeros AS found,
    CAST(other_med * numbers AS BIGINT) AS compared_with
  FROM zeros_loo
  WHERE other_med >= 0.05 AND zero_rate < other_med / 5
  UNION ALL
  -- Per-list zeros dropped to blanks: active non-other parts exist in >= 3 and >= 10% of positive-total sibling offices,
  -- zero-rate drops > 5x below >= 3 other cycles (>= 25% median), and >= 10 offices (>= 50%) force blank active parts to zero.
  SELECT 'zeros_left_out', replace(concat(total, '_', list), ' ', '_'), "State_Abbr", "Year",
    zeros, CAST(other_med * cells AS BIGINT)
  FROM list_zeros_loo
  WHERE offices >= 10 AND forced_zero_offices >= 10 AND 2 * forced_zero_offices >= offices
    AND other_med >= 0.25 AND zero_rate < other_med / 5
  UNION ALL
  -- Mail double-count checks (#1-#4), sent_without_unreturned (#5), and rejected_include_others (#6).
  SELECT reading, list, "State_Abbr", "Year", found, compared_with
  FROM (
    SELECT
      CASE m.idx
        WHEN 5 THEN 'sent_without_unreturned'
        WHEN 6 THEN 'rejected_include_others'
        ELSE 'state_exact_double_count'
      END AS reading,
      CASE m.idx
        WHEN 1 THEN 'mail_trans_tot_minus_parts_eq_trans_tot'
        WHEN 2 THEN 'mail_ret_minus_parts_eq_retrn_tot'
        WHEN 3 THEN 'mail_count_minus_turnout_mail_eq_count_tot'
        WHEN 4 THEN 'turnout_mail_minus_mail_count_eq_count_tot'
        WHEN 5 THEN 'mail_trans_tot'
        ELSE 'mail_rej_tot'
      END AS list,
      s."State_Abbr", s."Year",
      CAST(CASE m.idx WHEN 1 THEN s.h1 WHEN 2 THEN s.h2 WHEN 3 THEN s.h3 WHEN 4 THEN s.h4 WHEN 5 THEN s.h5 ELSE s.h6 END AS BIGINT) AS found,
      CAST(CASE m.idx WHEN 1 THEN s.e1 WHEN 2 THEN s.e2 WHEN 3 THEN s.e3 WHEN 4 THEN s.e3 WHEN 5 THEN s.e5 ELSE s.e6 END AS BIGINT) AS compared_with,
      CASE m.idx
        WHEN 1 THEN s.e1 >= 5 AND s.h1 >= 5 AND 2 * s.h1 >= s.e1
        WHEN 2 THEN s.e2 >= 5 AND s.h2 >= 5 AND 2 * s.h2 >= s.e2
        WHEN 3 THEN s.e3 >= 5 AND s.h3 >= 5 AND 2 * s.h3 >= s.e3
        WHEN 4 THEN s.e3 >= 5 AND s.h4 >= 5 AND 2 * s.h4 >= s.e3
        WHEN 5 THEN s.h5 >= 5 AND 2 * s.h5 >= s.e5
        ELSE s.h6 >= 5 AND 10 * s.h6 >= 3 * s.e6
      END AS keep
    FROM mail_state s
    CROSS JOIN (VALUES (1), (2), (3), (4), (5), (6)) AS m (idx)
  ) AS mail_readings
  WHERE keep
  UNION ALL
  -- Exact statewide additive double-count on ways of voting vs turnout_tot.
  SELECT 'state_exact_double_count', list, "State_Abbr", "Year", found, compared_with
  FROM (
    SELECT
      CASE t.idx
        WHEN 1 THEN 'ways_minus_turnout_eq_turnout_uocava'
        WHEN 2 THEN 'ways_minus_turnout_eq_count_tot'
        WHEN 3 THEN 'ways_minus_turnout_eq_turnout_prov'
        ELSE 'ways_minus_turnout_eq_turnout_ev'
      END AS list,
      s."State_Abbr", s."Year",
      CAST(CASE t.idx WHEN 1 THEN s.h1 WHEN 2 THEN s.h2 WHEN 3 THEN s.h3 ELSE s.h4 END AS BIGINT) AS found,
      CAST(CASE t.idx WHEN 1 THEN s.e1 WHEN 2 THEN s.e2 WHEN 3 THEN s.e3 ELSE s.e4 END AS BIGINT) AS compared_with,
      CASE t.idx
        WHEN 1 THEN s.e1 >= 5 AND s.h1 >= 5 AND 2 * s.h1 >= s.e1
        WHEN 2 THEN s.e2 >= 5 AND s.h2 >= 5 AND 2 * s.h2 >= s.e2
        WHEN 3 THEN s.e3 >= 5 AND s.h3 >= 5 AND 2 * s.h3 >= s.e3
        ELSE s.e4 >= 5 AND s.h4 >= 5 AND 2 * s.h4 >= s.e4
      END AS keep
    FROM turnout_state s
    CROSS JOIN (VALUES (1), (2), (3), (4)) AS t (idx)
  ) AS turnout_readings
  WHERE keep
  UNION ALL
  SELECT 'overseas_voters_of_another_year', 'turnout_uocava', "State_Abbr", "Year",
    max(CASE WHEN other_year <> "Year" THEN offices END),
    coalesce(max(CASE WHEN other_year = "Year" THEN offices END), 0)
  FROM overseas
  GROUP BY "State_Abbr", "Year"
  HAVING max(CASE WHEN other_year <> "Year" THEN offices END) >= 8
    AND max(CASE WHEN other_year <> "Year" THEN offices END) > coalesce(max(CASE WHEN other_year = "Year" THEN offices END), 0)
  UNION ALL
  SELECT 'filed_again', section, "State_Abbr", "Year", count(*), 0
  FROM again GROUP BY section, "State_Abbr", "Year" HAVING count(*) >= 3
  UNION ALL
  SELECT 'in_thousands', question, "State_Abbr", "Year", count(CASE WHEN 300 * number < med THEN 1 END), count(*)
  FROM big_steady
  WHERE low_cnt <= 1
  GROUP BY question, "State_Abbr", "Year"
  HAVING count(*) >= 5 AND 5 * count(CASE WHEN 300 * number < med THEN 1 END) >= 4 * count(*)
  UNION ALL
  SELECT 'same_as_another_question', concat(question, '_and_', other_question), "State_Abbr", "Year", same_offices, offices
  FROM pairs_scored
  WHERE pair_states >= 10 AND matching_states <= 5 AND 20 * same_offices >= 19 * offices AND large_offices >= 5
  UNION ALL
  SELECT 'sources_far_from_total', question, "State_Abbr", "Year", CAST(sum(parts) AS BIGINT), CAST(sum(number) AS BIGINT)
  FROM sources
  GROUP BY question, "State_Abbr", "Year"
  HAVING count(*) >= 8 AND ((sum(parts) >= 3000 AND 5 * count(CASE WHEN 10 * parts > 13 * number + 100 THEN 1 END) > 3 * count(*))
    OR (question <> 'reg_tot' AND avg(answers) >= 4 AND sum(number) >= 3000 AND 5 * sum(parts) < sum(number)))
  UNION ALL
  -- All offices together have more than another answer allows, or most offices do and all together at least a fiftieth more.
  SELECT 'above_its_limit', concat(question, '_and_', limit_question), "State_Abbr", "Year",
    CAST(sum(part_total) AS BIGINT), CAST(sum(allowed_total) AS BIGINT)
  FROM limit_enriched
  GROUP BY question, limit_question, "State_Abbr", "Year"
  HAVING 10 * sum(part_total) >= 11 * sum(allowed_total) + 1000
    OR (count(*) >= 10 AND 50 * sum(part_total) >= 51 * sum(allowed_total)
      AND 2 * count(CASE WHEN part_total > allowed_total + 2 THEN 1 END) >= count(*))
  UNION ALL
  -- Every state that leaves inactive voters out of its total must be known: `shared/eavs_regist_tot.json` names them.
  SELECT 'total_without_inactive', 'regist_tot', "State_Abbr", "Year", count(CASE WHEN number = active THEN 1 END), count(*)
  FROM registered GROUP BY "State_Abbr", "Year" HAVING count(*) >= 5 AND 3 * count(CASE WHEN number = active THEN 1 END) >= count(*)
  UNION ALL
  -- A question whose numbers jump in the whole country at once was filed, or put together, under another question's name.
  SELECT 'country_far_from_other_years', question, 'US', "Year", CAST(number AS BIGINT), CAST(other_med * voters AS BIGINT)
  FROM country_loo
  WHERE number >= 1000 AND share > 20 * other_med
  UNION ALL
  -- Nearly every office has the same number of poll workers for each precinct.
  SELECT 'poll_workers_worked_out', 'pworker_tot', "State_Abbr", "Year", max(offices), sum(offices)
  FROM (
    SELECT "State_Abbr", "Year", each_precinct, count(*) AS offices
    FROM poll_workers
    GROUP BY "State_Abbr", "Year", each_precinct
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
