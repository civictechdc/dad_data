-- Offices whose list of voters doesn't balance across consecutive cycles, for survey_unusual_numbers:
-- the prior list, plus new registrations, minus removals, compared with the current list.
-- Raw accounting gaps are separated from peer-adjusted state screening; a single-question attribution
-- is emitted only when one unique substitution cuts BOTH the peer-adjusted deviation (> 50%) AND
-- the raw accounting gap (>= 50%), preventing worsening substitutions in states with a skewed median gap.
-- Usual counts are stratified by election cycle kind (Year % 4) and scaled by least(voters, voters_before).
-- Endpoint regist_tot (near_voters_after IS NULL) is attributed only when corroborated by turnout divergence.
WITH office_lists AS (
  SELECT l.eavs_row_id, l."Year", l."State_Abbr", l.office_code, l.place_id, l.place_name, l.number AS voters,
         turnout.number AS turnout,
         count(*) OVER (PARTITION BY l."State_Abbr", l.office_code, l."Year") AS office_year_rows
  FROM usable_numbers l
  LEFT JOIN usable_numbers active ON active.eavs_row_id = l.eavs_row_id AND active.question = 'regist_actv'
  LEFT JOIN usable_numbers inactive ON inactive.eavs_row_id = l.eavs_row_id AND inactive.question = 'regist_inctv'
  LEFT JOIN usable_numbers turnout ON turnout.eavs_row_id = l.eavs_row_id AND turnout.question = 'turnout_tot' AND turnout.number > 0
  WHERE l.question = 'regist_tot' AND upper(coalesce(trim(l.office_code), '')) NOT IN ('', 'NA')
    -- A total that leaves out the inactive voters whom the office counts apart can't be compared with lists that have them.
    AND NOT (l.number = coalesce(active.number, -1) AND coalesce(inactive.number, 0) > 0.01 * l.number)
), lists AS (
  SELECT l.eavs_row_id, l."Year", l."State_Abbr", l.office_code, l.place_id, l.place_name, l.voters, l.turnout,
         joined.number AS joined, gone.number AS gone,
         lag(l.eavs_row_id) OVER office AS row_before,
         lag(l."Year") OVER office AS year_before,
         lag(l.place_id) OVER office AS place_id_before,
         lag(l.place_name) OVER office AS place_name_before,
         lag(l.voters) OVER office AS voters_before,
         lag(l."Year", 2) OVER office AS year_earlier,
         lag(l.voters, 2) OVER office AS voters_earlier,
         lead(l."Year") OVER office AS year_after,
         lead(l.voters) OVER office AS voters_after,
         lag(l."Year") OVER same_kind AS year_prev_same_kind,
         lag(l.voters) OVER same_kind AS voters_prev_same_kind,
         lag(l.turnout) OVER same_kind AS turnout_prev_same_kind
  FROM office_lists l
  LEFT JOIN usable_numbers joined ON joined.eavs_row_id = l.eavs_row_id AND joined.question = 'reg_valid' AND joined.number > 0
  LEFT JOIN usable_numbers gone ON gone.eavs_row_id = l.eavs_row_id AND gone.question = 'remov_tot' AND gone.number > 0
  WHERE l.office_year_rows = 1 AND l.voters > 0
  WINDOW office AS (PARTITION BY l."State_Abbr", l.office_code ORDER BY l."Year", l.eavs_row_id),
         same_kind AS (PARTITION BY l."State_Abbr", l.office_code, l."Year" % 4 ORDER BY l."Year", l.eavs_row_id)
), usual AS (
  -- The office's other surveys of the same election kind (Year % 4), scaled by least(voters, voters_before);
  -- require at least two other same-kind years per metric.
  SELECT one.eavs_row_id,
         CASE WHEN count(other.joined) >= 2
              THEN least(max(one.voters), coalesce(max(one.voters_before), max(one.voters))) * median(other.joined / other.voters) END AS joined,
         CASE WHEN count(other.gone) >= 2
              THEN least(max(one.voters), coalesce(max(one.voters_before), max(one.voters))) * median(other.gone / other.voters) END AS gone
  FROM lists one
  JOIN lists other
    ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code
   AND other."Year" <> one."Year" AND other."Year" % 4 = one."Year" % 4
  GROUP BY one.eavs_row_id
), gaps AS (
  SELECT *, voters_before + joined - gone AS expected, greatest(voters, voters_before) AS size,
         (voters - voters_before - joined + gone) / greatest(voters, voters_before) AS gap,
         CASE WHEN year_before - year_earlier <= 4 THEN year_earlier END AS near_year_earlier,
         CASE WHEN year_before - year_earlier <= 4 THEN voters_earlier END AS near_voters_earlier,
         CASE WHEN year_after - "Year" <= 4 THEN year_after END AS near_year_after,
         CASE WHEN year_after - "Year" <= 4 THEN voters_after END AS near_voters_after,
         (turnout IS NOT NULL AND turnout > voters) IS TRUE
           OR (turnout IS NOT NULL AND turnout_prev_same_kind > 0 AND voters_prev_same_kind > 0
               AND "Year" - year_prev_same_kind <= 8
               AND abs(ln((turnout / voters) / (turnout_prev_same_kind / voters_prev_same_kind))) > ln(1.5)) IS TRUE
           AS turnout_corroborates_endpoint
  FROM lists
  WHERE year_before = "Year" - 2 AND joined IS NOT NULL AND gone IS NOT NULL
), states AS (
  SELECT *, median(gap) OVER state AS usual_gap, count(*) OVER state AS offices
  FROM gaps
  WINDOW state AS (PARTITION BY "Year", "State_Abbr")
), compared AS (
  SELECT *, gap - usual_gap AS off, median(abs(gap - usual_gap)) OVER (PARTITION BY "Year", "State_Abbr") AS usually_off
  FROM states
), tried AS (
  -- Evaluate both peer-adjusted (`without_*`) and raw accounting (`raw_without_*`) residuals for each candidate.
  -- Require `near_voters_after IS NOT NULL` or corroborated turnout divergence before attributing endpoint `regist_tot`.
  SELECT c.*, usual.joined AS usual_joined, usual.gone AS usual_gone,
         abs(c.off + (c.joined - usual.joined) / c.size) AS without_joined,
         abs(c.gap + (c.joined - usual.joined) / c.size) AS raw_without_joined,
         abs(c.off - (c.gone - usual.gone) / c.size) AS without_gone,
         abs(c.gap - (c.gone - usual.gone) / c.size) AS raw_without_gone,
         CASE WHEN (c.near_voters_after IS NOT NULL OR c.turnout_corroborates_endpoint)
               AND (c.voters < least(c.voters_before, coalesce(c.near_voters_after, c.near_voters_earlier))
                 OR c.voters > greatest(c.voters_before, coalesce(c.near_voters_after, c.near_voters_earlier)))
              THEN abs(c.off - (c.voters - coalesce(c.near_voters_after, c.near_voters_earlier)) / c.size)
         END AS without_list,
         CASE WHEN (c.near_voters_after IS NOT NULL OR c.turnout_corroborates_endpoint)
               AND (c.voters < least(c.voters_before, coalesce(c.near_voters_after, c.near_voters_earlier))
                 OR c.voters > greatest(c.voters_before, coalesce(c.near_voters_after, c.near_voters_earlier)))
              THEN abs(c.gap - (c.voters - coalesce(c.near_voters_after, c.near_voters_earlier)) / c.size)
         END AS raw_without_list,
         CASE WHEN c.voters_before < least(c.voters, coalesce(c.near_voters_earlier, c.near_voters_after))
                OR c.voters_before > greatest(c.voters, coalesce(c.near_voters_earlier, c.near_voters_after))
              THEN abs(c.off + (c.voters_before - coalesce(c.near_voters_earlier, c.near_voters_after)) / c.size)
         END AS without_list_before,
         CASE WHEN c.voters_before < least(c.voters, coalesce(c.near_voters_earlier, c.near_voters_after))
                OR c.voters_before > greatest(c.voters, coalesce(c.near_voters_earlier, c.near_voters_after))
              THEN abs(c.gap + (c.voters_before - coalesce(c.near_voters_earlier, c.near_voters_after)) / c.size)
         END AS raw_without_list_before
  FROM compared c
  LEFT JOIN usual ON usual.eavs_row_id = c.eavs_row_id
  -- With only two nearby lists, nothing says which of them is odd.
  WHERE c.offices >= 10 AND c.size >= 1000 AND abs(c.off) > 0.15 AND abs(c.off) > 5 * greatest(c.usually_off, 0.01)
    AND abs(c.gap) > 0.0
    AND coalesce(c.near_voters_earlier, c.near_voters_after) IS NOT NULL
), candidates AS (
  SELECT *,
         CASE WHEN without_joined < 0.5 * abs(off) AND raw_without_joined <= 0.5 * abs(gap) THEN 1 ELSE 0 END
         + CASE WHEN without_gone < 0.5 * abs(off) AND raw_without_gone <= 0.5 * abs(gap) THEN 1 ELSE 0 END
         + CASE WHEN without_list < 0.5 * abs(off) AND raw_without_list <= 0.5 * abs(gap) THEN 1 ELSE 0 END
         + CASE WHEN without_list_before < 0.5 * abs(off) AND raw_without_list_before <= 0.5 * abs(gap) THEN 1 ELSE 0 END AS matches,
         CASE
           WHEN without_gone < 0.5 * abs(off) AND raw_without_gone <= 0.5 * abs(gap) THEN 'remov_tot'
           WHEN without_joined < 0.5 * abs(off) AND raw_without_joined <= 0.5 * abs(gap) THEN 'reg_valid'
           WHEN without_list < 0.5 * abs(off) AND raw_without_list <= 0.5 * abs(gap) THEN 'regist_tot'
           WHEN without_list_before < 0.5 * abs(off) AND raw_without_list_before <= 0.5 * abs(gap) THEN 'regist_tot before'
         END AS odd
  FROM tried
), named AS (
  SELECT * FROM candidates WHERE matches = 1
), told AS (
  SELECT CASE odd WHEN 'regist_tot before' THEN row_before ELSE eavs_row_id END AS eavs_row_id, split_part(odd, ' ', 1) AS question,
         CASE odd WHEN 'regist_tot before' THEN year_before ELSE "Year" END AS "Year", "State_Abbr",
         CASE odd WHEN 'regist_tot before' THEN place_id_before ELSE place_id END AS place_id,
         CASE odd WHEN 'regist_tot before' THEN place_name_before ELSE place_name END AS place_name,
         CASE odd WHEN 'remov_tot' THEN gone WHEN 'reg_valid' THEN joined WHEN 'regist_tot' THEN voters ELSE voters_before END AS number,
         CASE odd WHEN 'remov_tot' THEN usual_gone WHEN 'reg_valid' THEN usual_joined END AS usual_number, abs(off) AS off,
         'The office reported ' || with_commas(CAST(voters_before AS BIGINT)) || ' voters in ' || CAST(year_before AS VARCHAR)
           || '. Adding the ' || with_commas(CAST(joined AS BIGINT))
           || CASE WHEN CAST(joined AS BIGINT) = 1 THEN ' new registration' ELSE ' new registrations' END
           || ' and taking off the ' || with_commas(CAST(gone AS BIGINT))
           || CASE WHEN CAST(gone AS BIGINT) = 1 THEN ' removal' ELSE ' removals' END
           || ' that it reported since then gives '
           || CASE WHEN CAST(expected AS BIGINT) < 0 THEN '-' || with_commas(CAST(abs(CAST(expected AS BIGINT)) AS BIGINT))
                ELSE with_commas(CAST(expected AS BIGINT)) END
           || ', but it reported ' || with_commas(CAST(voters AS BIGINT)) || ' in ' || CAST("Year" AS VARCHAR) || '. That is '
           || with_commas(CAST(abs(CAST(voters AS BIGINT) - CAST(expected AS BIGINT)) AS BIGINT))
           || CASE WHEN CAST(voters AS BIGINT) >= CAST(expected AS BIGINT) THEN ' more' ELSE ' fewer' END
           || ', or ' || CAST(CAST(round(100 * abs(gap)) AS BIGINT) AS VARCHAR)
           || '% of the larger list (' || with_commas(CAST(size AS BIGINT)) || '). In the state''s typical office in '
           || CAST("Year" AS VARCHAR)
           || CASE WHEN round(100 * abs(usual_gap)) = 0 THEN ', the list and this sum are less than 1% apart.'
                ELSE ', the list is about ' || CAST(CAST(round(100 * abs(usual_gap)) AS BIGINT) AS VARCHAR) || '% '
                  || CASE WHEN usual_gap > 0 THEN 'above' ELSE 'below' END || ' this sum.' END
           || CASE odd
                WHEN 'regist_tot' THEN ' The list of ' || CAST("Year" AS VARCHAR)
                WHEN 'regist_tot before' THEN ' The list of ' || CAST(year_before AS VARCHAR)
                ELSE ' With the number of ' || CASE odd WHEN 'remov_tot' THEN 'removals' ELSE 'new registrations' END
                  || ' that is usual for this office before a ' || CASE WHEN "Year" % 4 = 0 THEN 'presidential election' ELSE 'midterm' END
                  || ' and for a list of this size (about '
                  || with_commas(CAST(round(CASE odd WHEN 'remov_tot' THEN usual_gone ELSE usual_joined END) AS BIGINT)) || ')' END
           || CASE WHEN odd LIKE 'regist_tot%' THEN ' also stands out from the ones nearby: '
                  || with_commas(CAST(CASE odd WHEN 'regist_tot' THEN voters_before ELSE voters END AS BIGINT)) || ' in '
                  || CAST(CASE odd WHEN 'regist_tot' THEN year_before ELSE "Year" END AS VARCHAR) || ' and '
                  || with_commas(CAST(CASE odd WHEN 'regist_tot' THEN coalesce(near_voters_after, near_voters_earlier) ELSE coalesce(near_voters_earlier, near_voters_after) END AS BIGINT)) || ' in '
                  || CAST(CASE odd WHEN 'regist_tot' THEN coalesce(near_year_after, near_year_earlier) ELSE coalesce(near_year_earlier, near_year_after) END AS VARCHAR)
                  || '. With the '
                  || CAST(CASE odd WHEN 'regist_tot' THEN coalesce(near_year_after, near_year_earlier) ELSE coalesce(near_year_earlier, near_year_after) END AS VARCHAR)
                  || ' list in its place' ELSE '' END
           || ', the difference would be at most half as large. One of these numbers may be wrong, or the office may have changed how it counts its list.' AS evidence
  FROM named
), detail_parts AS (
  SELECT cells.eavs_row_id, cell['question'] AS question, cell['number'] AS number
  FROM (
    SELECT d.eavs_row_id,
           unnest(make_array({each number in timeseries_details: named_struct('question', '$c', 'number', d.$c)})) AS cell
    FROM timeseries_details d
    JOIN (SELECT DISTINCT eavs_row_id FROM told) listed ON listed.eavs_row_id = d.eavs_row_id
  ) AS cells
  LEFT JOIN (SELECT DISTINCT eavs_row_id, question FROM survey_inconsistent_numbers WHERE level = 'office') marked
    ON marked.eavs_row_id = cells.eavs_row_id AND marked.question = cell['question']
  WHERE cell['number'] >= 0 AND marked.question IS NULL AND NOT regexp_like(cell['question'], '_oth[0-9]*$')
), all_parts AS (
  SELECT eavs_row_id, question, number FROM usable_numbers
  UNION ALL
  SELECT eavs_row_id, question, number FROM detail_parts
), parts AS (
  -- One reason or one way to sign up can be all that makes the total odd. Then it is as doubtful as the total.
  -- survey_unusual_numbers compares voters who died with the deaths in the county, which says more.
  SELECT part.eavs_row_id, part.question, told."Year", told."State_Abbr", told.place_id, told.place_name, part.number, told.off,
         'This part alone is above the ' || with_commas(CAST(round(told.usual_number) AS BIGINT)) || ' that the office usually reports for all ' || totals.words
           || ' before a ' || CASE WHEN told."Year" % 4 = 0 THEN 'presidential election' ELSE 'midterm' END || '. ' || told.evidence AS evidence
  FROM told
  JOIN survey_totals totals ON totals.total = told.question
  JOIN all_parts part ON part.eavs_row_id = told.eavs_row_id AND regexp_like(part.question, totals.parts)
  WHERE told.number > told.usual_number AND part.number > round(told.usual_number) AND part.question NOT IN (told.question, 'remov_death')
)
-- One list can fail twice, next to the one before and the one after. Then the larger gap explains it.
SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, place_name, number, evidence
FROM (
  SELECT *, row_number() OVER (PARTITION BY eavs_row_id, question ORDER BY off DESC, evidence) AS place
  FROM (SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, place_name, number, off, evidence FROM told UNION ALL SELECT * FROM parts) AS every_one
) AS ranked
WHERE place = 1
