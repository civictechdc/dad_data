-- Each voter counts for real turnout over the turnout people claimed, and each nonvoter for the same
-- with the shares who did not vote. The state's total then matches real turnout.
WITH turnout AS (
  -- Three states gave no total for 2008, so use the votes for the top office.
  SELECT "Year", "State_Abbr", coalesce(vep_turnout_rate, share(highest_office_votes, vep)) AS rate
  FROM uf_vep_turnout
), adjusted AS (
  SELECT s."Year", s."State_Abbr", t.rate,
         t.rate / share(s.voters, s.voters + s.nonvoters) AS voter,
         (1 - t.rate) / share(s.nonvoters, s.voters + s.nonvoters) AS nonvoter,
         s.disability_voters, s.disability_nonvoters, s.nondisability_voters, s.nondisability_nonvoters
  FROM cps_voting_state s
  LEFT JOIN turnout t ON t."Year" = s."Year" AND t."State_Abbr" = s."State_Abbr"
), rates AS (
  SELECT "Year", "State_Abbr", rate,
         share(disability_voters * voter, disability_voters * voter + disability_nonvoters * nonvoter) AS disability,
         share(nondisability_voters * voter, nondisability_voters * voter + nondisability_nonvoters * nonvoter) AS nondisability
  FROM adjusted
)
SELECT "Year", "State_Abbr",
       rate AS raked_turnout_rate,
       disability AS raked_disability_turnout_rate,
       nondisability AS raked_nondisability_turnout_rate,
       disability - nondisability AS raked_disability_turnout_gap
FROM rates
