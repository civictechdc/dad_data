-- Whole states whose number for a question is far from their own other surveys, for every registered voter.
-- The rule for one office trusts what a whole state does at once. Most mistakes in the survey are a whole state's, so this one looks at the states.
WITH state_cells AS (
  -- Every question, next to the voter weight of the offices that answered it (`coalesce(j.voters, t.regist_tot, t.turnout_tot)`
  -- so North Dakota, which has no voter registration, is never dropped). `jurisdictions` leaves out each 0 that stands for no answer.
  SELECT t.eavs_row_id, t."Year", t."State_Abbr", coalesce(j.voters, CASE WHEN t.regist_tot >= 0 THEN t.regist_tot END, CASE WHEN t.turnout_tot >= 0 THEN t.turnout_tot END) AS voters,
         t.regist_tot > 0 AS has_regist,
         unnest(make_array({each number in timeseries: named_struct('question', '$c', 'number', j.$c)})) AS cell
  FROM timeseries t JOIN jurisdictions j ON j.eavs_row_id = t.eavs_row_id
  WHERE coalesce(j.voters, CASE WHEN t.regist_tot >= 0 THEN t.regist_tot END, CASE WHEN t.turnout_tot >= 0 THEN t.turnout_tot END) > 0
  UNION ALL
  SELECT t.eavs_row_id, t."Year", t."State_Abbr", coalesce(j.voters, CASE WHEN t.regist_tot >= 0 THEN t.regist_tot END, CASE WHEN t.turnout_tot >= 0 THEN t.turnout_tot END) AS voters,
         t.regist_tot > 0 AS has_regist,
         unnest(make_array({each number in timeseries_details: named_struct('question', '$c', 'number', d.$c)}))
  FROM timeseries t
  JOIN jurisdictions j ON j.eavs_row_id = t.eavs_row_id
  JOIN timeseries_details d ON d.eavs_row_id = t.eavs_row_id
  WHERE coalesce(j.voters, CASE WHEN t.regist_tot >= 0 THEN t.regist_tot END, CASE WHEN t.turnout_tot >= 0 THEN t.turnout_tot END) > 0
), state_sums AS (
  SELECT cell['question'] AS question, c."State_Abbr", c."Year", sum(cell['number']) AS number, max(cell['number']) AS largest,
         sum(cell['number']) / sum(c.voters) AS share, sum(c.voters) AS voters, max(whole.voters) AS state_voters,
         bool_or(c.has_regist) IS TRUE AS has_regist
  FROM state_cells c
  JOIN (
    SELECT t."State_Abbr", t."Year", sum(coalesce(j.voters, CASE WHEN t.regist_tot >= 0 THEN t.regist_tot END, CASE WHEN t.turnout_tot >= 0 THEN t.turnout_tot END)) AS voters
    FROM timeseries t JOIN jurisdictions j ON j.eavs_row_id = t.eavs_row_id
    WHERE coalesce(j.voters, CASE WHEN t.regist_tot >= 0 THEN t.regist_tot END, CASE WHEN t.turnout_tot >= 0 THEN t.turnout_tot END) > 0
    GROUP BY t."State_Abbr", t."Year"
  ) whole
    ON whole."State_Abbr" = c."State_Abbr" AND whole."Year" = c."Year"
  LEFT JOIN (SELECT DISTINCT eavs_row_id, question FROM survey_inconsistent_numbers WHERE level = 'office') marked
    ON marked.eavs_row_id = c.eavs_row_id AND marked.question = cell['question']
  WHERE cell['number'] >= 0 AND marked.question IS NULL
    -- What "other" kinds and the models of a machine stand for changes from one survey to the next. How people vote changes with the law.
    AND NOT regexp_like(cell['question'], '_oth[0-9]*(_|$)|_count[123]$|^vrs_|^turnout_(ed|ev|mail|allmail)$')
  GROUP BY cell['question'], c."State_Abbr", c."Year"
  -- The rest says nothing about the state where the offices with a usable number have fewer than half of its voters.
  HAVING 2 * sum(c.voters) >= max(whole.voters)
), split_questions AS (
  -- The form of 2024 asks for two or three numbers where the older ones asked for one. Automatic registrations were part of those
  -- at the motor vehicle office, forms from polling places part of those in person, ballots by fax or online often stood under email,
  -- address updates were split into in-jurisdiction and cross-jurisdiction changes, and confirmation-notice updates were split from no-change.
  SELECT replace(replace(replace(regexp_replace(regexp_replace(question, '_(fax|online)_', '_email_'), '_(in|out)jurischng$', '_updt'), '_automatic', '_dmv'), '_polls', '_inpers'), 'confnotc_update', 'confnotc_nochange') AS question,
         "State_Abbr", "Year", sum(number) AS number
  FROM state_sums
  WHERE regexp_like(question, '^(trans|retrn|count)_(fax|online)_|^reg(tot|new|dup|rej)_(automatic|polls)$|^reg_(in|out)jurischng$|^confnotc_update$')
  GROUP BY 1, "State_Abbr", "Year"
), state_neighbors AS (
  -- The surveys right before and after, or the last two before. That way one survey near 0 doesn't hide another one.
  -- Far fewer people vote in a midterm, so a midterm has to be low next to other midterms too.
  SELECT question, "State_Abbr", "Year",
         CASE WHEN lead(share) OVER surveys IS NULL THEN lag("Year", 2) OVER surveys ELSE lag("Year") OVER surveys END AS first_neighbor,
         CASE WHEN lead(share) OVER surveys IS NULL THEN lag(share, 2) OVER surveys ELSE lag(share) OVER surveys END AS first_share,
         coalesce(lead("Year") OVER surveys, lag("Year") OVER surveys) AS second_neighbor,
         coalesce(lead(share) OVER surveys, lag(share) OVER surveys) AS second_share,
         least(lag(share) OVER like_it, coalesce(lead(share) OVER like_it, lag(share, 2) OVER like_it)) AS share_of_same_kind
  FROM state_sums
  WINDOW surveys AS (PARTITION BY question, "State_Abbr" ORDER BY "Year"), like_it AS (PARTITION BY question, "State_Abbr", "Year" % 4 ORDER BY "Year")
), state_compared AS (
  -- The surveys with a 0 say that a 0 isn't new, but not how much is usual.
  -- Track same-cycle-kind (Year % 4) bounds so midterms are not flagged against presidential-only history and vice versa.
  SELECT one.question, one."State_Abbr", one."Year", one.number, one.share, one.voters, one.state_voters, one.has_regist,
         sum(CASE WHEN other.number > 0 THEN 1 ELSE 0 END) AS other_surveys,
         sum(CASE WHEN other.number > 0 AND other."Year" % 4 = one."Year" % 4 THEN 1 ELSE 0 END) AS same_kind_surveys,
         min(nullif(other.share, 0)) AS lowest, max(other.share) AS highest, median(nullif(other.share, 0)) AS usual,
         min(nullif(CASE WHEN other."Year" % 4 = one."Year" % 4 THEN other.share END, 0)) AS same_kind_lowest,
         max(CASE WHEN other."Year" % 4 = one."Year" % 4 THEN other.share END) AS same_kind_highest,
         min(CASE WHEN other.number > 0 THEN other."Year" END) AS first_year, min(other.number) = 0 AS has_other_zeros
  FROM state_sums one
  JOIN state_sums other ON other.question = one.question AND other."State_Abbr" = one."State_Abbr" AND other."Year" <> one."Year"
  WHERE one.question IN (SELECT question FROM state_sums GROUP BY question HAVING max(largest) > 5)
  GROUP BY one.question, one."State_Abbr", one."Year", one.number, one.share, one.voters, one.state_voters, one.has_regist
  HAVING sum(CASE WHEN other.number > 0 THEN 1 ELSE 0 END) >= 3
), mail_voters AS (
  SELECT one."State_Abbr", one."Year", one.share, median(other.share) AS usual
  FROM (SELECT "State_Abbr", "Year", sum(coalesce(turnout_mail, 0) + coalesce(turnout_allmail, 0)) / sum(turnout_tot) AS share FROM timeseries WHERE turnout_tot > 0 GROUP BY "State_Abbr", "Year") one
  JOIN (SELECT "State_Abbr", "Year", sum(coalesce(turnout_mail, 0) + coalesce(turnout_allmail, 0)) / sum(turnout_tot) AS share FROM timeseries WHERE turnout_tot > 0 GROUP BY "State_Abbr", "Year") other
    ON other."State_Abbr" = one."State_Abbr" AND other."Year" <> one."Year"
  GROUP BY one."State_Abbr", one."Year", one.share
), state_rates AS (
  -- For every 100,000 voters, or for every million where a rate would come out near 0.
  SELECT s.*, n.first_neighbor, n.first_share, n.second_neighbor, n.second_share,
         CASE WHEN least(coalesce(nullif(s.share, 0), s.lowest), s.lowest) < 0.00005 THEN 1000000 ELSE 100000 END AS per,
         -- A question that a state had just begun to answer starts low. Require at least one same-cycle-kind peer (Year % 4).
         (5 * s.share < s.lowest AND s.same_kind_surveys >= 1 AND 5 * s.share < s.same_kind_lowest
           AND 1000000 * s.lowest >= 1 AND s."Year" > s.first_year AND NOT (s.number = 0 AND s.has_other_zeros)) IS TRUE AS below_all,
         (s.share > 5 * s.highest AND s.same_kind_surveys >= 1 AND s.share > 5 * s.same_kind_highest) IS TRUE AS above_all,
         (20 * s.share < least(n.first_share, n.second_share) AND 1000000 * least(n.first_share, n.second_share) >= 1
           AND n.first_share IS NOT NULL AND n.second_share IS NOT NULL AND (s."Year" % 4 = 0 OR 20 * s.share < n.share_of_same_kind)) IS TRUE AS below_neighbors
  FROM state_compared s
  JOIN state_neighbors n ON n.question = s.question AND n."State_Abbr" = s."State_Abbr" AND n."Year" = s."Year"
)
SELECT s.question, s."Year", s."State_Abbr", s.number,
       CASE WHEN s.voters < s.state_voters THEN 'The offices with a usable number, which have ' || CAST(floor(100 * s.voters / s.state_voters) AS INT) || ' percent of the state''s ' || CASE WHEN s.has_regist THEN 'registered voters' ELSE 'voters' END || ', together gave '
            ELSE 'The state''s offices together gave ' END || with_commas(CAST(s.number AS BIGINT))
         || CASE WHEN s.number = 0 THEN '' ELSE ', which is '
           || CASE WHEN s.per * s.share < 1 THEN 'fewer than 1' ELSE with_commas(CAST(round(s.per * s.share) AS BIGINT)) END
           || ' for every ' || with_commas(s.per) || CASE WHEN s.voters < s.state_voters THEN ' of their' ELSE '' END || ' ' || CASE WHEN s.has_regist THEN 'registered voters' ELSE 'voters' END END
         || '. In its ' || CAST(s.other_surveys AS VARCHAR) || ' other surveys with a usable number above 0 it was '
         || CASE WHEN s.per * s.lowest < 1 THEN 'fewer than 1' ELSE with_commas(CAST(round(s.per * s.lowest) AS BIGINT)) END
         || CASE WHEN round(s.per * s.lowest) = ceil(s.per * s.highest) THEN '' ELSE ' to ' || with_commas(CAST(ceil(s.per * s.highest) AS BIGINT)) END
         || CASE WHEN s.number = 0 THEN ' for every ' || with_commas(s.per) || ' ' || CASE WHEN s.has_regist THEN 'registered voters' ELSE 'voters' END ELSE '' END
         || CASE WHEN s.share > s.highest OR s.below_all THEN '' ELSE ', with ' || with_commas(CAST(round(s.per * s.first_share) AS BIGINT)) || ' in ' || CAST(s.first_neighbor AS VARCHAR)
           || ' and ' || with_commas(CAST(round(s.per * s.second_share) AS BIGINT)) || ' in ' || CAST(s.second_neighbor AS VARCHAR) END
         || '.'
         || CASE WHEN s."Year" >= 2024 AND regexp_like(s.question, '^reg(tot|new|dup|rej)?_') THEN ' Note that the 2024 survey redesigned Section A from forms to transactions, including splitting automatic registrations, polling-place registrations, and address changes.'
                 WHEN s."Year" >= 2022 AND s.question LIKE 'mail_rej%' THEN ' Note that the 2022 survey expanded mail-ballot rejection reason categories.'
                 ELSE '' END
         || ' A new law or a new way to count can explain that, and so can a mistake in the whole state.' AS evidence
FROM state_rates s
LEFT JOIN split_questions split ON split.question = s.question AND split."State_Abbr" = s."State_Abbr" AND split."Year" = s."Year"
LEFT JOIN doubtful_numbers known ON known.eavs_row_id IS NULL AND known.question = s.question AND known."State_Abbr" = s."State_Abbr" AND CAST(known."Year" AS BIGINT) = s."Year"
WHERE known.question IS NULL AND greatest(s.usual * s.voters, s.number) >= 200 AND abs(s.number - coalesce(s.usual, 0) * s.voters) >= 50
  AND (s.above_all OR s.below_all OR s.below_neighbors)
  AND (split.number > 0 AND (s.number + split.number) / s.voters BETWEEN s.lowest / 5 AND 5 * s.highest) IS NOT TRUE
  -- In 2020 far more people voted by mail nearly everywhere.
  AND NOT (s."Year" = 2020 AND s.question LIKE 'mail_%')
  -- Voters by mail are counted a second time in another section. Where that went up as well, more people did vote by mail.
  AND NOT (s.share > s.highest AND s.question IN ('mail_trans_tot', 'mail_ret', 'mail_count', 'mail_unret') AND EXISTS (
    SELECT 1 FROM mail_voters v WHERE v."State_Abbr" = s."State_Abbr" AND v."Year" = s."Year" AND v.share > 3 * v.usual))
