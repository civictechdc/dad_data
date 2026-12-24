-- Votes and blank ballots for president and senate in regular general elections. Some states count
-- their blank ballots in the total and some don't, so the votes are all ballots without the blank ones.
WITH regular AS (
  SELECT *, upper(stage) IN ('GEN', 'GENERAL') AS is_general,
         -- The file gives minor candidates 23,000 votes too many in Colorado and 3,000 in Wisconsin. The
         -- states certified 3,256,980 and 3,068,434.
         CASE WHEN upper(office) LIKE '%PRES%' AND "Year" = 2020 AND "State_Abbr" = 'CO' AND total_votes = 3279980 THEN 23000
              WHEN upper(office) LIKE '%PRES%' AND "Year" = 2012 AND "State_Abbr" = 'WI' AND total_votes = 3071434 THEN 3000
              ELSE 0 END AS extra_votes
  FROM medsl_state_summary
), general AS (
  SELECT *, CAST(coalesce(round(residual_votes / nullif(residual_vote_rate, 0)) - residual_votes, total_votes) AS BIGINT) - extra_votes AS votes,
         margin_pct * total_votes / (total_votes - extra_votes) AS margin,
         CASE WHEN upper(office) LIKE '%PRES%' THEN 'president'
              WHEN upper(office) LIKE '%SENATE%' THEN 'senate' END AS race
  FROM regular
  WHERE NOT special
    -- Not the general election's votes: Georgia's are the runoff's, Louisiana's are more than twice
    -- the ballots cast and in 2016 add the runoff's, West Virginia's are less than half of them, and
    -- Missouri's are 56,619 below the certified count.
    AND NOT (upper(office) LIKE '%SENATE%'
             AND ("Year", "State_Abbr") IN ((2008, 'GA'), (2014, 'LA'), (2016, 'LA'), (2006, 'WV'), (2022, 'MO')))
    AND (is_general IS TRUE OR (SELECT bool_or(is_general) FROM regular) IS NOT TRUE)
)
SELECT "Year", "State_Abbr",
       max(votes) FILTER (WHERE race = 'president') AS president_votes,
       max(residual_votes) FILTER (WHERE race = 'president') AS president_blank,
       max(residual_vote_rate) FILTER (WHERE race = 'president') AS president_blank_rate,
       max(margin) FILTER (WHERE race = 'president') AS president_margin,
       max(votes) FILTER (WHERE race = 'senate') AS senate_votes,
       max(residual_votes) FILTER (WHERE race = 'senate') AS senate_blank,
       max(residual_vote_rate) FILTER (WHERE race = 'senate') AS senate_blank_rate
FROM general
GROUP BY "Year", "State_Abbr"
