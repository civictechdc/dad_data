-- Presidential votes added up from counties. The older votes only check the survey, since a few counties are missing some.
SELECT "Year", "State_Abbr",
       count(*) AS matched,
       sum(votes) AS votes
FROM presidential_votes
WHERE "Year" >= 2020
GROUP BY "Year", "State_Abbr"
