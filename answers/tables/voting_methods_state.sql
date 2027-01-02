-- How people who vote in person vote in each state, from Verified Voting's list of election offices. Each
-- office is in one group, by what most of its voters use.
WITH offices AS (
  SELECT "Year", "State_Abbr", verifier_registered_voters AS voters,
         verifier_has_paperless_dre AS has_paperless,
         CASE WHEN verifier_ed_marking_method LIKE 'Hand marked paper ballots%' THEN 'Paper ballot marked by hand'
              WHEN verifier_ed_marking_method LIKE 'Hand marked punch card%' THEN 'Punch card'
              WHEN verifier_ed_marking_method = 'Ballot Marking Devices for all voters' THEN 'Machine that marks a paper ballot'
              WHEN verifier_ed_marking_method = 'DREs with VVPAT for all voters' THEN 'Electronic machine with a paper record'
              WHEN verifier_ed_marking_method = 'DREs without VVPAT for all voters' THEN 'Electronic machine without a paper record'
              WHEN verifier_ed_marking_method = 'Mechanical Lever Machine' THEN 'Lever machine'
              ELSE 'Not recorded' END AS voting_method
  FROM verified_voting_equipment
)
SELECT CAST("Year" AS BIGINT) AS "Year", "State_Abbr", voting_method,
       CASE WHEN voting_method <> 'Not recorded' THEN voting_method NOT IN ('Electronic machine without a paper record', 'Lever machine') END AS leaves_paper,
       count(*) AS offices,
       count(*) FILTER (WHERE has_paperless AND voting_method NOT IN ('Electronic machine without a paper record', 'Lever machine', 'Not recorded')) AS offices_some_without_paper,
       sum(voters) AS registered_voters
FROM offices
GROUP BY "Year", "State_Abbr", voting_method
