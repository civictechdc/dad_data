-- Numbers of one office that contradict its other answers, whatever the question. Each reading compares a number with another one
-- of the same office: its usual number, one of its parts, or the voters it has.
-- DataFusion expands each reference to a CTE. Rank each office once before pairing the few outliers in a state and year.
WITH numbers AS (
  SELECT eavs_row_id, question, section, "Year", "State_Abbr", office_code, number
  FROM survey_unmarked_numbers
),
-- 1. far_below_usual
core_nums AS (
  SELECT eavs_row_id, "State_Abbr", "Year", office_code, question, number
  FROM numbers
  WHERE question IN (
    'confnotc_tot', 'remov_tot', 'mail_trans_tot', 'mail_ret', 'mail_count',
    'trans_tot', 'retrn_tot', 'count_tot', 'prov_tot', 'reg_tot', 'pworker_tot'
  )
),
core_usual AS (
  SELECT "State_Abbr", office_code, question, median(number) AS usual_number,
    (array_sort(array_agg(number)))[2] AS second_lowest
  FROM core_nums
  GROUP BY "State_Abbr", office_code, question
  HAVING count(*) >= 6
),
-- A near-zero reading is the only low year if the second lowest reaches one fifth of the median.
-- Count all eligible offices, including those with small medians, but carry only possible readings.
state_lows AS (
  SELECT n.question, unnest(array_agg({'id': n.eavs_row_id, 'number': n.number, 'usual': u.usual_number})
    FILTER (WHERE u.usual_number >= 300 AND 5 * u.second_lowest >= u.usual_number
              AND 50 * n.number <= u.usual_number)) AS candidate
  FROM core_usual u
  JOIN core_nums n ON u."State_Abbr" = n."State_Abbr" AND u.office_code = n.office_code AND u.question = n.question
  WHERE n."Year" >= 2008
  GROUP BY n."State_Abbr", n."Year", n.question
  HAVING 4 * count(CASE WHEN 50 * n.number <= u.usual_number THEN 1 END) < count(*)
),
far_below_readings AS (
  SELECT candidate.id AS eavs_row_id, 'far_below_usual' AS reading, question,
    candidate.number AS number, candidate.usual AS other_number
  FROM state_lows
),
-- 2. voters_as_places (single-reference scoped median over pollplace_*/precinct_* only, zero voters GROUP BY):
place_nums AS (
  SELECT eavs_row_id, "State_Abbr", "Year", office_code, question, number
  FROM numbers
  WHERE split_part(question, '_', 1) IN ('pollplace', 'precinct')
),
place_usual AS (
  SELECT "State_Abbr", office_code, question, median(number) AS usual_number
  FROM place_nums
  GROUP BY "State_Abbr", office_code, question
),
voters_as_places_readings AS (
  SELECT n.eavs_row_id, 'voters_as_places' AS reading, n.question, n.number, b.number AS other_number
  FROM place_nums n
  JOIN place_usual u
    ON u."State_Abbr" = n."State_Abbr" AND u.office_code = n.office_code AND u.question = n.question
  JOIN survey_numbers b ON b.eavs_row_id = n.eavs_row_id AND b.question = 'turnout_tot'
  WHERE n.number >= 300 AND n."Year" >= 2008
    AND ((n.number >= 8 * (u.usual_number + 3) AND 20 * n.number >= b.number) OR 5 * n.number >= b.number)
),
-- 3. not_overseas_voters + mail_ballots_as_overseas (ONE scoped median over 4 overseas questions + ONE pass):
overseas_usual_base AS (
  SELECT "State_Abbr", office_code, question, median(number) AS usual_number, count(*) AS years
  FROM numbers
  WHERE question IN ('trans_tot', 'retrn_tot', 'count_tot', 'turnout_uocava')
  GROUP BY "State_Abbr", office_code, question
),
overseas_usual_summary AS (
  SELECT "State_Abbr", office_code,
    max(CASE WHEN question = 'trans_tot' THEN usual_number END) AS sent_usual,
    max(CASE WHEN question IN ('trans_tot', 'retrn_tot', 'count_tot') THEN usual_number END) AS max_overseas
  FROM overseas_usual_base
  GROUP BY "State_Abbr", office_code
),
overseas_voters AS (
  SELECT eavs_row_id,
    max(CASE WHEN question = 'turnout_tot' THEN number END) AS ballots,
    max(CASE WHEN question = 'mail_count' THEN number END) AS mail_counted,
    max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_returned,
    max(CASE WHEN question = 'mail_trans_tot' THEN number END) AS mail_sent
  FROM survey_numbers
  WHERE question IN ('turnout_tot', 'mail_count', 'mail_ret', 'mail_trans_tot')
  GROUP BY eavs_row_id
),
overseas_readings AS (
  SELECT o.eavs_row_id,
    CASE WHEN s.kind = 1 THEN 'not_overseas_voters' ELSE 'mail_ballots_as_overseas' END AS reading,
    o.question, o.number,
    CASE WHEN s.kind = 1 THEN o.own_usual ELSE o.max_overseas END AS other_number
  FROM (
    SELECT n.eavs_row_id, n.question, n.number,
      u.usual_number AS own_usual, u.years AS own_years,
      ou.sent_usual, ou.max_overseas,
      v.ballots, v.mail_counted, v.mail_returned, v.mail_sent
    FROM numbers n
    JOIN overseas_voters v ON v.eavs_row_id = n.eavs_row_id
    LEFT JOIN overseas_usual_base u
      ON u."State_Abbr" = n."State_Abbr" AND u.office_code = n.office_code AND u.question = n.question
    LEFT JOIN overseas_usual_summary ou
      ON ou."State_Abbr" = n."State_Abbr" AND ou.office_code = n.office_code
    WHERE (n.section IN ('trans', 'retrn', 'count') OR n.question = 'turnout_uocava') AND n.number >= 20
  ) o
  CROSS JOIN (VALUES (1), (2)) AS s (kind)
  WHERE (
      s.kind = 1 AND o.question IN ('trans_tot', 'retrn_tot', 'count_tot', 'turnout_uocava')
      AND o.own_years >= 4 AND o.number >= 50 AND o.number >= 20 * (o.own_usual + 1)
      AND o.number >= 3 * coalesce(o.sent_usual, 0)
      AND ((o.number >= 100 AND 100 * o.number >= o.ballots) OR o.number IN (o.mail_counted, o.mail_returned))
    )
    OR (
      s.kind = 2 AND o.max_overseas IS NOT NULL AND 2 * o.number >= 5 * (o.max_overseas + 1)
      AND (o.number = o.mail_counted OR o.number = o.mail_returned OR o.number = o.mail_sent)
    )
),
-- 4. voters_left_over (narrow marked_ways over 5 turnout_* questions, CROSS JOIN short, single other_surveys pass):
marked_ways AS (
  SELECT eavs_row_id
  FROM (
    SELECT eavs_row_id, 0 AS src FROM survey_numbers
    WHERE question IN ('turnout_ed', 'turnout_ev', 'turnout_mail', 'turnout_allmail', 'turnout_prov')
    UNION ALL
    SELECT eavs_row_id, 1 AS src FROM numbers
    WHERE question IN ('turnout_ed', 'turnout_ev', 'turnout_mail', 'turnout_allmail', 'turnout_prov')
  ) mw
  GROUP BY eavs_row_id
  HAVING count(CASE WHEN src = 0 THEN 1 END) > count(CASE WHEN src = 1 THEN 1 END)
),
offered AS (
  SELECT "Year", "State_Abbr",
    2 * count(CASE WHEN early > 0 THEN 1 END) >= count(*) AS early,
    2 * count(CASE WHEN by_mail > 0 THEN 1 END) >= count(*) AS by_mail,
    2 * count(CASE WHEN all_mail > 0 THEN 1 END) >= count(*) AS all_mail,
    count(CASE WHEN early > 0 THEN 1 END) = 0 AS nobody_early
  FROM survey_ways_of_voting WHERE ballots > 0 GROUP BY "Year", "State_Abbr"
),
left_over AS (
  SELECT ways.*, offered.early AS early_offered, offered.by_mail AS mail_offered,
    4 * ways.by_mail < counted.number AND 2 * coalesce(ways.all_mail, 0) < counted.number
      AND 10 * ways.voters >= 8 * (counted.number - ways.by_mail)
      AND 4 * ways.voters <= 5 * (counted.number - ways.by_mail) AS fits_counted,
    ways."Year" <> 2020 AND ways.by_mail IS NOT NULL AND (ways.early IS NOT NULL OR offered.nobody_early) AS nothing_blank
  FROM (SELECT *, ballots - added AS voters FROM survey_ways_of_voting) ways
  JOIN offered ON offered."Year" = ways."Year" AND offered."State_Abbr" = ways."State_Abbr"
  LEFT JOIN marked_ways ON marked_ways.eavs_row_id = ways.eavs_row_id
  LEFT JOIN (SELECT eavs_row_id, number FROM numbers WHERE question = 'mail_count' AND number >= 20) counted
    ON counted.eavs_row_id = ways.eavs_row_id
  WHERE marked_ways.eavs_row_id IS NULL AND ways."Year" >= 2008 AND ways.election_day > 0 AND ways.voters >= 20
    AND (ways.early IS NOT NULL OR NOT offered.early) AND (ways.by_mail IS NOT NULL OR NOT offered.by_mail)
    AND (ways.all_mail IS NOT NULL OR NOT offered.all_mail)
),
short AS (
  SELECT lo.eavs_row_id, lo."Year", lo."State_Abbr", lo.office_code,
    CASE s.k WHEN 1 THEN 'turnout_ed' WHEN 2 THEN 'turnout_mail' ELSE 'turnout_ev' END AS question,
    CASE s.k WHEN 1 THEN lo.election_day WHEN 2 THEN lo.by_mail ELSE lo.early END AS number,
    lo.ballots, lo.voters, s.k = 2 AND lo.fits_counted AS fits_counted
  FROM left_over lo
  CROSS JOIN (VALUES (1), (2), (3)) AS s (k)
  WHERE (s.k = 1 AND lo.nothing_blank)
    OR (s.k = 2 AND (lo.mail_offered OR lo.fits_counted) AND lo.by_mail IS NOT NULL)
    OR (s.k = 3 AND lo.early_offered AND lo.early IS NOT NULL)
),
other_surveys AS (
  SELECT short.*, other.number AS other_number, abs(other."Year" - short."Year") = 4 AS is_next
  FROM short
  LEFT JOIN (
    SELECT "State_Abbr", office_code, question, "Year", number
    FROM numbers
    WHERE question IN ('turnout_ed', 'turnout_mail', 'turnout_ev') AND "Year" <> 2020
  ) other ON other."State_Abbr" = short."State_Abbr" AND other.office_code = short.office_code
    AND other.question = short.question AND other."Year" <> short."Year"
),
-- The mail count can explain the gap even when the office has no other surveys.
voters_left_over_readings AS (
  SELECT eavs_row_id, 'voters_left_over' AS reading, question, number, voters AS other_number
  FROM (
    SELECT eavs_row_id, question, number, ballots, voters,
      bool_or(is_next AND (
        (question <> 'turnout_ed' AND other_number >= 40 AND 4 * number < other_number AND 2 * voters >= other_number AND voters <= 2 * other_number)
        OR (5 * voters >= ballots AND 10 * voters >= 8 * (other_number - number) AND 4 * voters <= 5 * (other_number - number))
      )) AS hit_next,
      bool_or(fits_counted) AS hit_counted, count(other_number) AS n_other,
      median(other_number) AS med_other
    FROM other_surveys
    GROUP BY eavs_row_id, question, number, ballots, voters
  ) g
  WHERE hit_counted OR hit_next
    OR (n_other >= 2 AND (
      (question <> 'turnout_ed' AND med_other >= 40 AND 4 * number < med_other AND 2 * voters >= med_other AND voters <= 2 * med_other)
      OR (5 * voters >= ballots AND 10 * voters >= 8 * (med_other - number) AND 4 * voters <= 5 * (med_other - number))
    ))
),
-- 5. above_its_limit (narrow limit_parts/allowed/with + tiny 3-question extras + voters):
limits AS (
  SELECT asked.question, regexp_replace(asked.question, concat('^', list.question, '$'), list.limit_question) AS limit_question,
    regexp_replace(asked.question, concat('^', list.question, '$'), list.with_question) AS with_question
  FROM survey_limits list JOIN (SELECT DISTINCT question FROM numbers WHERE number > 0) AS asked
    ON regexp_like(asked.question, concat('^', list.question, '$'))
),
limit_extras AS (
  SELECT eavs_row_id,
    max(CASE WHEN question = 'fwab_count_tot' THEN number END) AS fwab_count_tot,
    max(CASE WHEN question = 'fwab_rec_tot' THEN number END) AS fwab_rec_tot,
    max(CASE WHEN question = 'sdr_tot' THEN number END) AS sdr_tot
  FROM numbers
  WHERE question IN ('fwab_count_tot', 'fwab_rec_tot', 'sdr_tot')
  GROUP BY eavs_row_id
),
limit_voters AS (
  SELECT eavs_row_id,
    max(CASE WHEN question = 'mail_count' THEN number END) AS mail_counted,
    max(CASE WHEN question = 'mail_ret' THEN number END) AS mail_returned
  FROM survey_numbers
  WHERE question IN ('regist_tot', 'turnout_tot', 'mail_count', 'mail_ret', 'mail_trans_tot')
  GROUP BY eavs_row_id
),
-- Build the hash tables from the small optional lookups and stream the positive parts through them.
limit_parts AS (
  SELECT p.eavs_row_id, p."State_Abbr", p."Year", p.question, p.number, l.limit_question,
    coalesce(added.number, 0) AS added
  FROM (
    SELECT a.eavs_row_id, a.question, a.number
    FROM (SELECT DISTINCT with_question FROM limits WHERE with_question IS NOT NULL) lw
    JOIN numbers a ON a.question = lw.with_question
  ) added
  RIGHT JOIN (limits l JOIN numbers p ON p.question = l.question)
    ON added.eavs_row_id = p.eavs_row_id AND added.question = l.with_question
  WHERE p.number > 0
),
adjusted_parts AS (
  SELECT p.*,
    greatest(
      CASE WHEN p.question IN ('turnout_uocava', 'count_tot', 'count_us', 'count_oc', 'rej_tot', 'rej_us', 'rej_oc') THEN coalesce(ex.fwab_count_tot, 0) ELSE 0 END,
      CASE WHEN p.question = 'turnout_uocava' THEN coalesce(ex.fwab_rec_tot, 0) ELSE 0 END
    ) AS write_ins,
    CASE WHEN p.question = 'turnout_tot' AND p.limit_question = 'regist_tot' THEN coalesce(ex.sdr_tot, 0) ELSE 0 END AS same_day
  FROM limit_extras ex RIGHT JOIN limit_parts p ON ex.eavs_row_id = p.eavs_row_id
  WHERE NOT (p.question = 'turnout_tot' AND p.limit_question = 'regist_tot' AND p."State_Abbr" = 'ND')
    -- EAVS 2008 pollplace_tot excluded election offices across several states.
    AND NOT (p.question IN ('pollplace_ed_tot', 'pollplace_ev_tot') AND p.limit_question = 'pollplace_tot' AND p."Year" < 2010)
),
above_limit_readings AS (
  SELECT part.eavs_row_id, 'above_its_limit' AS reading, part.question, part.number, min(allowed.number) AS other_number
  FROM adjusted_parts part
  JOIN numbers allowed ON allowed.eavs_row_id = part.eavs_row_id AND allowed.question = part.limit_question
  JOIN limit_voters lv ON lv.eavs_row_id = part.eavs_row_id
  -- Active registration and strict single-section subsets cannot exceed their parent total even by one.
  WHERE CASE WHEN (part.question = 'regist_actv' AND part.limit_question = 'regist_tot')
                  OR part.question IN (
                    'dropbox_ed_tot', 'dropbox_ev_tot', 'sdr_ed', 'sdr_noed',
                    'mail_ret_dropbox_tot', 'fpca_rej_tot'
                  )
             THEN part.number > allowed.number
             ELSE 10 * (part.number + part.added) >= 11 * (allowed.number + part.write_ins + part.same_day) + 200 END
    AND (allowed.number > 0 OR (part."Year" >= 2008 AND (allowed.section <> 'mail' OR coalesce(greatest(lv.mail_counted, lv.mail_returned), 0) = 0)))
  GROUP BY part.eavs_row_id, part.question, part.number
),
-- 6. Only these questions can cross either voter threshold. Keep every year, including small values, for the median.
voter_questions AS (
  SELECT * FROM numbers
  WHERE question IN ('confnotc_tot', 'confnotc_unret')
    OR (section NOT IN ('mail', 'confnotc', 'turnout') AND question NOT LIKE 'remov_oth%')
),
voter_ratios AS (
  SELECT n.eavs_row_id, n."State_Abbr", n."Year", n.office_code, n.section, n.question, n.number,
    v.registered, v.ballots,
    count(*) OVER (PARTITION BY n."State_Abbr", n."Year", n.question) AS state_peers,
    count(CASE WHEN n.number >= v.registered THEN 1 END) OVER (PARTITION BY n."State_Abbr", n."Year", n.question) AS state_over_1x
  FROM (
    SELECT eavs_row_id,
      max(CASE WHEN question = 'regist_tot' THEN number END) AS registered,
      max(CASE WHEN question = 'turnout_tot' THEN number END) AS ballots
    FROM survey_numbers WHERE question IN ('regist_tot', 'turnout_tot') GROUP BY eavs_row_id
    HAVING max(CASE WHEN question = 'regist_tot' THEN number END) > 0
  ) v JOIN voter_questions n ON v.eavs_row_id = n.eavs_row_id
),
voter_medians AS (
  SELECT "State_Abbr", office_code, question, median(number) AS med, count(*) AS yrs
  FROM voter_questions
  GROUP BY "State_Abbr", office_code, question
),
voter_scored AS (
  SELECT r.eavs_row_id, r."State_Abbr", r."Year", r.section, r.question, r.number, r.registered,
    r.state_peers, r.state_over_1x, m.med, m.yrs,
    r.registered >= 1000 AND ((r.section = 'confnotc' AND r.number >= 2 * r.registered)
      OR (r.question IN ('reg_tot', 'reg_valid', 'reg_updt') AND 2 * r.number >= 5 * r.registered)) AS far_above_voters,
    r.registered >= coalesce(r.ballots, 0) AND r.section <> 'confnotc'
      AND (r.number >= r.registered OR r.section NOT IN ('reg', 'regtot', 'regnew', 'regdup', 'regrej', 'sdr')) AS near_voters,
    count(CASE WHEN m.yrs >= 2 AND r.number >= 3 * m.med THEN 1 END)
      OVER (PARTITION BY r."State_Abbr", r."Year", r.question) AS state_over_3x_med
  FROM voter_ratios r
  JOIN voter_medians m
    ON m."State_Abbr" = r."State_Abbr" AND m.office_code = r.office_code AND m.question = r.question
),
more_than_voters_readings AS (
  SELECT eavs_row_id, 'more_than_the_voters' AS reading, question, number, registered AS other_number
  FROM voter_scored
  WHERE number >= 300 AND 2 * number >= registered
    AND yrs >= 2
    AND (far_above_voters OR near_voters)
    AND ((far_above_voters AND number >= 3 * med)
      OR (near_voters AND number >= 10 * (med + 1)))
    -- Suppress statewide Section A / AVR / redistricting regime shifts (>= 25% of >= 5 same-state-year peers).
    AND NOT (
      section IN ('confnotc', 'reg', 'regtot', 'regnew', 'regdup', 'regrej', 'sdr')
      AND state_peers >= 5
      AND (4 * state_over_1x >= state_peers OR 4 * state_over_3x_med >= state_peers)
    )
),
-- 7. counts_other_voters (single-pass window over 3 regist_* questions, 1x scan):
counts_other_voters_readings AS (
  SELECT eavs_row_id, 'counts_other_voters' AS reading, 'regist_tot' AS question, number,
    CASE WHEN number = active THEN all_voters ELSE active END AS other_number
  FROM (
    SELECT eavs_row_id, number, active, all_voters,
      count(*) OVER (PARTITION BY "State_Abbr", "Year") AS offices,
      count(CASE WHEN number = active THEN 1 END) OVER (PARTITION BY "State_Abbr", "Year") AS only_active,
      count(CASE WHEN number = all_voters THEN 1 END) OVER (PARTITION BY "State_Abbr", "Year") AS with_inactive
    FROM (
      SELECT eavs_row_id, "State_Abbr", "Year",
        max(CASE WHEN question = 'regist_tot' THEN number END) AS number,
        max(CASE WHEN question = 'regist_actv' THEN number END) AS active,
        max(CASE WHEN question = 'regist_actv' THEN number END) + max(CASE WHEN question = 'regist_inctv' THEN number END) AS all_voters,
        max(CASE WHEN question = 'regist_inctv' THEN number END) AS inactive
      FROM numbers WHERE question IN ('regist_tot', 'regist_actv', 'regist_inctv')
      GROUP BY eavs_row_id, "State_Abbr", "Year"
    ) reg
    WHERE number IS NOT NULL AND active IS NOT NULL AND inactive IS NOT NULL
      AND inactive >= 20 AND 50 * inactive >= number
  ) w
  WHERE offices >= 5
    AND ((3 * only_active >= 2 * offices AND number = all_voters)
      OR (3 * with_inactive >= 2 * offices AND number = active))
),
-- 8. prov_countfull above_its_limit (single-pass window over 3 prov_* questions, 1x scan):
prov_limit_readings AS (
  SELECT eavs_row_id, 'above_its_limit' AS reading, 'prov_countfull' AS question, prov_countfull AS number, turnout_prov AS other_number
  FROM (
    SELECT eavs_row_id, prov_countfull, turnout_prov,
      count(CASE WHEN greatest(prov_countfull + prov_countpart, turnout_prov) > 20 THEN 1 END)
        OVER (PARTITION BY "State_Abbr", "Year") AS elig,
      count(CASE WHEN greatest(prov_countfull + prov_countpart, turnout_prov) > 20
        AND abs((prov_countfull + prov_countpart) - turnout_prov) <= greatest(20, 0.1 * greatest(prov_countfull + prov_countpart, turnout_prov)) THEN 1 END)
        OVER (PARTITION BY "State_Abbr", "Year") AS ok
    FROM (
      SELECT eavs_row_id, "State_Abbr", "Year",
        max(CASE WHEN question = 'turnout_prov' THEN number END) AS turnout_prov,
        max(CASE WHEN question = 'prov_countfull' THEN number END) AS prov_countfull,
        coalesce(max(CASE WHEN question = 'prov_countpart' THEN number END), 0) AS prov_countpart
      FROM numbers WHERE question IN ('turnout_prov', 'prov_countfull', 'prov_countpart')
      GROUP BY eavs_row_id, "State_Abbr", "Year"
      HAVING max(CASE WHEN question = 'turnout_prov' THEN number END) IS NOT NULL
        AND max(CASE WHEN question = 'prov_countfull' THEN number END) IS NOT NULL
        AND greatest(max(CASE WHEN question = 'prov_countfull' THEN number END) + coalesce(max(CASE WHEN question = 'prov_countpart' THEN number END), 0),
          max(CASE WHEN question = 'turnout_prov' THEN number END)) >= 1
    ) pp
  ) w
  WHERE elig >= 5 AND 5 * ok >= 4 * elig AND prov_countfull > 0 AND 10 * prov_countfull >= 11 * turnout_prov + 200
),
-- 9. mail_swap_reciprocal
mail_swap_candidates AS (
  SELECT eavs_row_id, "State_Abbr", "Year", turnout_mail, mail_count, diff, name_line, code_line
  FROM (
    SELECT eavs_row_id, "State_Abbr", "Year", turnout_mail, mail_count, turnout_mail - mail_count AS diff,
      CAST(row_number() OVER (PARTITION BY "Year", "State_Abbr" ORDER BY regexp_replace(office_name, '[^A-Z0-9]', '', 'g'), office_code) AS BIGINT) AS name_line,
      CAST(row_number() OVER (PARTITION BY "Year", "State_Abbr" ORDER BY office_code, office_name) AS BIGINT) AS code_line,
      count(CASE WHEN greatest(turnout_mail, mail_count) > 20 THEN 1 END) OVER (PARTITION BY "Year", "State_Abbr") AS elig,
      count(CASE WHEN greatest(turnout_mail, mail_count) > 20 AND abs(turnout_mail - mail_count) <= greatest(20, 0.1 * greatest(turnout_mail, mail_count)) THEN 1 END) OVER (PARTITION BY "Year", "State_Abbr") AS ok
    FROM (
      SELECT eavs_row_id, "State_Abbr", "Year",
        split_part(eavs_row_id, '|', 3) AS office_code,
        upper(split_part(eavs_row_id, '|', 4)) AS office_name,
        max(CASE WHEN question = 'turnout_mail' THEN number END) AS turnout_mail,
        max(CASE WHEN question = 'mail_count' THEN number END) AS mail_count
      FROM numbers WHERE question IN ('turnout_mail', 'mail_count')
      GROUP BY eavs_row_id, "State_Abbr", "Year"
      HAVING max(CASE WHEN question = 'turnout_mail' THEN number END) IS NOT NULL
        AND max(CASE WHEN question = 'mail_count' THEN number END) IS NOT NULL
    ) mp
  ) ranked
  WHERE elig >= 5 AND 5 * ok >= 4 * elig
    AND turnout_mail > 0 AND mail_count > 0
    AND abs(diff) >= 200 AND 4 * abs(diff) >= least(turnout_mail, mail_count)
),
-- Pair the outliers only after ranking the full set of reporting offices.
mail_pairs AS (
  SELECT *, unnest(array_agg({'eavs_row_id': eavs_row_id, 'mail_count': mail_count, 'turnout_mail': turnout_mail,
    'diff': diff, 'name_line': name_line, 'code_line': code_line}) OVER (PARTITION BY "Year", "State_Abbr")) AS b
  FROM mail_swap_candidates
),
mail_swaps AS (
  SELECT a.eavs_row_id, a.mail_count, b.mail_count AS other_mail_count
  FROM mail_pairs a
  WHERE a.eavs_row_id <> b.eavs_row_id
    AND (abs(a.name_line - b.name_line) <= 6 OR abs(a.code_line - b.code_line) <= 6)
    AND 20 * abs(a.diff + b.diff) <= greatest(abs(a.diff), abs(b.diff))
    AND a.diff * b.diff < 0
    AND abs(a.mail_count - b.turnout_mail) <= greatest(20, 0.1 * greatest(a.mail_count, b.turnout_mail))
    AND abs(b.mail_count - a.turnout_mail) <= greatest(20, 0.1 * greatest(b.mail_count, a.turnout_mail))
  QUALIFY row_number() OVER (PARTITION BY a.eavs_row_id ORDER BY abs(a.diff + b.diff), b.eavs_row_id) = 1
),
-- 10. Death checks (consecutive 24-month deaths when odd-year estimates exist, bridged to 2022 county FIPS)
deaths_bridged AS (
  SELECT CASE county_fips
           WHEN '46113' THEN '46102'
           WHEN '02270' THEN '02158'
           WHEN '51515' THEN '51019'
           ELSE county_fips
         END AS county_fips,
         "Year",
         sum(deaths) AS deaths
  FROM county_deaths
  GROUP BY 1, 2
),
died AS (
  SELECT cur.county_fips, cur."Year",
    cur.deaths + coalesce(prev.deaths, cur.deaths) AS deaths_2yr
  FROM deaths_bridged cur
  LEFT JOIN deaths_bridged prev
    ON prev.county_fips = cur.county_fips AND prev."Year" = cur."Year" - 1
  WHERE cur."Year" % 2 = 0
  UNION ALL
  SELECT county_fips, 2010 AS "Year",
    CASE WHEN count(*) FILTER (WHERE "Year" IN (2009, 2011)) = 2
         THEN sum(deaths) FILTER (WHERE "Year" IN (2009, 2011))
         WHEN count(*) FILTER (WHERE "Year" IN (2008, 2012)) = 2
         THEN sum(deaths) FILTER (WHERE "Year" IN (2008, 2012))
    END AS deaths_2yr
  FROM deaths_bridged
  WHERE "Year" IN (2008, 2009, 2011, 2012)
  GROUP BY county_fips
  HAVING count(*) FILTER (WHERE "Year" IN (2009, 2011)) = 2
      OR count(*) FILTER (WHERE "Year" IN (2008, 2012)) = 2
),
single_counties AS (
  SELECT min(code.eavs_row_id) AS eavs_row_id, code.county_fips_2022
  FROM survey_place_codes code
  WHERE code.county_fips_2022 IS NOT NULL
    AND split_part(code.eavs_row_id, '|', 5) = '1'
    AND NOT (split_part(code.eavs_row_id, '|', 2) = 'CT' AND CAST(split_part(code.eavs_row_id, '|', 1) AS BIGINT) < 2022)
  GROUP BY split_part(code.eavs_row_id, '|', 1), code.county_fips_2022
  HAVING count(*) = 1
),
county_offices AS (
  SELECT eavs_row_id, CAST(split_part(eavs_row_id, '|', 1) AS BIGINT) AS "Year",
    split_part(eavs_row_id, '|', 2) AS "State_Abbr",
    split_part(eavs_row_id, '|', 3) AS office_code,
    upper(split_part(eavs_row_id, '|', 4)) AS office_name, county_fips_2022
  FROM single_counties
),
death_ratios AS (
  SELECT sc.eavs_row_id, sc."Year", sc."State_Abbr", sc.office_code, sc.office_name, sc.county_fips_2022,
    dn.remov_death, died.deaths_2yr, dn.remov_tot,
    lag(dn.remov_death) OVER (PARTITION BY sc.county_fips_2022 ORDER BY sc."Year") AS prior_remov_death,
    lag(died.deaths_2yr) OVER (PARTITION BY sc.county_fips_2022 ORDER BY sc."Year") AS prior_deaths_2yr,
    lag(sc."Year") OVER (PARTITION BY sc.county_fips_2022 ORDER BY sc."Year") AS prior_year,
    CAST(row_number() OVER (PARTITION BY sc."Year", sc."State_Abbr" ORDER BY regexp_replace(sc.office_name, '[^A-Z0-9]', '', 'g'), sc.office_code) AS BIGINT) AS name_line,
    CAST(row_number() OVER (PARTITION BY sc."Year", sc."State_Abbr" ORDER BY sc.office_code, sc.office_name) AS BIGINT) AS code_line,
    count(CASE WHEN died.deaths_2yr >= 100 THEN 1 END) OVER (PARTITION BY sc."Year", sc."State_Abbr") AS dlb_cnt,
    count(CASE WHEN died.deaths_2yr >= 100 AND dn.remov_death < 0.45 * died.deaths_2yr THEN 1 END) OVER (PARTITION BY sc."Year", sc."State_Abbr") AS dlb_low
  FROM county_offices sc
  JOIN died ON died.county_fips = sc.county_fips_2022 AND died."Year" = sc."Year"
  JOIN (
    SELECT eavs_row_id,
      max(CASE WHEN question = 'remov_death' THEN number END) AS remov_death,
      max(CASE WHEN question = 'remov_tot' THEN number END) AS remov_tot
    FROM numbers WHERE question IN ('remov_death', 'remov_tot')
    GROUP BY eavs_row_id
    HAVING max(CASE WHEN question = 'remov_death' THEN number END) IS NOT NULL
  ) dn ON dn.eavs_row_id = sc.eavs_row_id
  WHERE died.deaths_2yr > 0
),
namesake_fips AS (
  SELECT * FROM (VALUES
    ('29189', '29510'), ('24005', '24510'),
    ('51059', '51600'), ('51067', '51620'), ('51159', '51760'), ('51161', '51770')
  ) AS pairs (fips_a, fips_b)
),
-- Keep the independent prior-year check even in state-years where swaps are suppressed.
death_signals AS (
  SELECT *,
    remov_death > 2.2 * deaths_2yr + 50 AND prior_year = "Year" - 2
      AND prior_deaths_2yr > 0 AND prior_remov_death >= 0.4 * prior_deaths_2yr
      AND coalesce(remov_tot, remov_death) >= remov_death AS spike,
    NOT (dlb_cnt >= 5 AND 5 * dlb_low >= dlb_cnt) AND deaths_2yr >= 100 AND remov_tot IS NOT NULL AS swap_eligible
  FROM death_ratios
),
death_candidates AS (
  SELECT *, swap_eligible AND remov_death > 1.8 * deaths_2yr AS high,
    swap_eligible AND remov_death < 0.45 * deaths_2yr AS low,
    regexp_replace(office_name, '\s+(CITY|COUNTY|PARISH)$', '') AS place_name,
    CASE WHEN regexp_like(office_name, ' (CITY|COUNTY|PARISH)$') THEN regexp_replace(office_name, '^.* ', '') END AS suffix
  FROM death_signals
),
-- Each high office needs only the low candidates from the same state and year.
death_peers AS (
  SELECT *, array_agg({'eavs_row_id': eavs_row_id, 'remov_death': remov_death, 'deaths_2yr': deaths_2yr,
    'remov_tot': remov_tot, 'county_fips_2022': county_fips_2022, 'place_name': place_name, 'suffix': suffix,
    'name_line': name_line, 'code_line': code_line}) FILTER (WHERE low) OVER (PARTITION BY "Year", "State_Abbr") AS lows
  FROM death_candidates
  WHERE spike OR high OR low
),
death_pairs AS (
  -- The null peer gives the prior-year check its own row, even if no other county qualifies.
  SELECT *, unnest(array_append(lows, NULL)) AS b FROM death_peers WHERE spike OR high
),
death_readings AS (
  SELECT DISTINCT CASE WHEN side.s = 1 THEN a.eavs_row_id ELSE b.eavs_row_id END AS eavs_row_id,
    CASE WHEN b.eavs_row_id IS NULL THEN 'remov_death_above_deaths' ELSE 'remov_death_swapped' END AS reading,
    'remov_death' AS question,
    CASE WHEN side.s = 1 THEN a.remov_death ELSE b.remov_death END AS number,
    CASE WHEN side.s = 1 THEN a.deaths_2yr ELSE b.deaths_2yr END AS other_number
  FROM (SELECT *, b.county_fips_2022 AS other_fips FROM death_pairs) a
  CROSS JOIN (VALUES (1), (2)) AS side (s)
  WHERE (a.spike AND b.eavs_row_id IS NULL AND side.s = 1)
    OR (a.high AND b.eavs_row_id <> a.eavs_row_id
      AND b.remov_death BETWEEN 0.5 * a.deaths_2yr AND 1.2 * a.deaths_2yr
      AND a.remov_death BETWEEN 0.5 * b.deaths_2yr AND 1.2 * b.deaths_2yr
      AND ((a.remov_tot > b.remov_tot AND a.deaths_2yr < b.deaths_2yr) OR (a.remov_tot < b.remov_tot AND a.deaths_2yr > b.deaths_2yr))
      AND (
        abs(a.name_line - b.name_line) <= 6 OR abs(a.code_line - b.code_line) <= 6
        OR EXISTS (SELECT 1 FROM namesake_fips nf WHERE (a.county_fips_2022 = nf.fips_a AND a.other_fips = nf.fips_b)
          OR (a.county_fips_2022 = nf.fips_b AND a.other_fips = nf.fips_a))
        OR (a.place_name = b.place_name AND a.suffix <> b.suffix)
      )
    )
),
-- 11. Count nearby machine values as well, but emit only offices that reported the code itself.
machines AS (
  SELECT eavs_row_id, "State_Abbr", "Year", question, number
  FROM numbers WHERE regexp_like(question, '(_count[0-9]|^vrs_count)$')
),
codes AS (
  SELECT count(DISTINCT CASE WHEN machines.number = code.code THEN machines.eavs_row_id END) AS offices,
    unnest(array_agg({'id': machines.eavs_row_id, 'question': machines.question, 'number': machines.number})
      FILTER (WHERE machines.number = code.code)) AS machine
  FROM machines JOIN (VALUES (77), (88), (99)) AS code (code) ON machines.number BETWEEN code.code - 10 AND code.code + 10
  WHERE machines."Year" >= 2018
  GROUP BY machines."State_Abbr", machines."Year", code.code
  HAVING count(DISTINCT CASE WHEN machines.number = code.code THEN machines.eavs_row_id END) >= 4
    AND 3 * count(CASE WHEN machines.number = code.code THEN 1 END) >= count(CASE WHEN machines.number <> code.code THEN 1 END)
),
-- 12. Compare positive parts to their own total first. Only exceptions need a group or another list scan.
list_parts AS (
  SELECT n.eavs_row_id, n."Year", n."State_Abbr", l.total, l.list, l.adds_up, n.question, n.number
  FROM (
    SELECT total, list, adds_up, question, TRY_CAST(first_year AS BIGINT) AS first_year, TRY_CAST(last_year AS BIGINT) AS last_year
    FROM survey_lists
  ) l JOIN numbers n ON n.question = l.question
  WHERE n.number > 0
    AND (l.first_year IS NULL OR n."Year" >= l.first_year)
    AND (l.last_year IS NULL OR n."Year" <= l.last_year)
),
total_below_part_readings AS (
  SELECT t.eavs_row_id, 'total_below_a_part' AS reading, t.question, t.number, max(p.number) AS other_number
  FROM (SELECT DISTINCT total FROM survey_lists) l
  JOIN numbers t ON l.total = t.question
  JOIN list_parts p ON p.eavs_row_id = t.eavs_row_id AND p.total = t.question
  WHERE p.question <> 'regist_inctv' AND p.number > t.number
  GROUP BY t.eavs_row_id, t.question, t.number
),
adding_parts AS (
  SELECT * FROM list_parts
  WHERE adds_up AND question NOT IN ('turnout_allmail', 'count_oth')
    AND total NOT IN ('prov_rej', 'prov_tot', 'regist_tot')
    AND NOT (total = 'reg_tot' AND list = 'kind')
),
copied_totals AS (
  SELECT p.*
  FROM adding_parts p
  JOIN numbers t ON t.eavs_row_id = p.eavs_row_id AND t.question = p.total AND t.number = p.number
  WHERE p.number >= 100 AND t.number >= 100
),
part_is_total_readings AS (
  SELECT c.eavs_row_id, 'part_is_the_total' AS reading, c.question, c.number, sum(p.number) AS other_number
  FROM copied_totals c
  LEFT JOIN survey_ways_of_voting ways ON ways.eavs_row_id = c.eavs_row_id
  LEFT JOIN offered ON offered."Year" = c."Year" AND offered."State_Abbr" = c."State_Abbr"
  JOIN adding_parts p ON p.eavs_row_id = c.eavs_row_id AND p.total = c.total AND p.list = c.list
  WHERE NOT (c.question = 'turnout_mail' AND (coalesce(ways.all_mail, 0) > 0 OR coalesce(offered.all_mail, false)))
  GROUP BY c.eavs_row_id, c.total, c.list, c.question, c.number
  HAVING max(p.number) = c.number AND sum(p.number) - c.number >= greatest(20, 0.01 * c.number)
),
readings AS (
  SELECT eavs_row_id, reading, question, number, other_number FROM voters_left_over_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM far_below_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM total_below_part_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM above_limit_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM voters_as_places_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM overseas_readings
  UNION ALL
  -- Direct zero-GROUP-BY join for nobody_removed:
  SELECT n.eavs_row_id, 'nobody_removed', n.question, n.number, r.number
  FROM (SELECT eavs_row_id, question, number FROM numbers WHERE question = 'remov_tot' AND number = 0) n
  JOIN (SELECT eavs_row_id, number FROM survey_numbers WHERE question = 'regist_tot' AND number >= 5000) r
    ON r.eavs_row_id = n.eavs_row_id
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM more_than_voters_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM counts_other_voters_readings
  UNION ALL
  SELECT eavs_row_id, 'voters_twice', 'turnout_allmail', all_mail, by_mail
  FROM survey_ways_of_voting
  WHERE all_mail >= 20 AND by_mail >= 20 AND added - ballots >= 20 AND 20 * added >= 21 * ballots
    AND 20 * abs(ballots - (added - least(all_mail, by_mail))) <= ballots + 400
  UNION ALL
  SELECT ways.eavs_row_id, 'everyone_on_election_day', 'turnout_ed', ways.election_day, coalesce(others.number, 0)
  FROM survey_ways_of_voting ways
  LEFT JOIN (
    SELECT eavs_row_id, sum(number) AS number FROM numbers WHERE question IN ('mail_count', 'count_tot', 'prov_countfull') GROUP BY eavs_row_id
  ) AS others ON others.eavs_row_id = ways.eavs_row_id
  WHERE ways.election_day = ways.ballots
    AND (ways.ballots >= 1000 OR (ways.ballots >= 100 AND others.number >= 20))
  UNION ALL
  SELECT eavs_row_id, 'mail_swap_reciprocal', 'mail_count', mail_count, other_mail_count FROM mail_swaps
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM prov_limit_readings
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM death_readings
  UNION ALL
  -- Direct zero-GROUP-BY join for too_many_machines:
  SELECT m.eavs_row_id, 'too_many_machines', m.question, m.number, b.number
  FROM (SELECT eavs_row_id, question, number FROM machines WHERE number >= 200) m
  JOIN (SELECT eavs_row_id, number FROM survey_numbers WHERE question = 'turnout_tot' AND number > 0) b
    ON b.eavs_row_id = m.eavs_row_id
  WHERE 25 * m.number > b.number
  UNION ALL
  SELECT machine.id, 'code_as_number', machine.question, machine.number, offices FROM codes
  UNION ALL
  SELECT eavs_row_id, 'a_fraction', question, number, floor(number) FROM numbers WHERE number <> floor(number)
  UNION ALL
  SELECT eavs_row_id, 'negative_count', question, number, 0
  FROM numbers
  WHERE number < 0 AND number NOT IN (-66, -77, -88, -99, -99999)
  UNION ALL
  SELECT eavs_row_id, reading, question, number, other_number FROM part_is_total_readings
)
SELECT readings.eavs_row_id, readings.reading, readings.question, CAST(split_part(readings.eavs_row_id, '|', 1) AS BIGINT) AS "Year",
  split_part(readings.eavs_row_id, '|', 2) AS "State_Abbr", split_part(readings.eavs_row_id, '|', 4) AS office_name,
  readings.number, readings.other_number,
  -- Strict accounting subsets cannot exceed their total even by one; other parts a little above their total are listed, not judged.
  -- Offices that follow the federal EAC standard (active + inactive) in active-only states are listed for awareness, not judged clearly wrong.
  (readings.reading <> 'total_below_a_part'
    OR readings.question IN ('regist_tot', 'sdr_tot', 'dropbox_tot', 'fpca_rej_tot')
    OR 10 * readings.other_number >= 11 * readings.number + 200
    OR (readings.number = 0 AND CAST(split_part(readings.eavs_row_id, '|', 1) AS BIGINT) >= 2008))
    AND NOT (readings.reading = 'counts_other_voters' AND readings.number > readings.other_number) AS clearly_wrong,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('number_can_be_right.', readings.question) AND answer."State_Abbr" = split_part(readings.eavs_row_id, '|', 2)
      AND answer.years = split_part(readings.eavs_row_id, '|', 1) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM readings LEFT JOIN survey_place_codes code ON code.eavs_row_id = readings.eavs_row_id
