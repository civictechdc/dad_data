-- Presidential votes added up from counties.
SELECT "Year", "State_Abbr",
       count(*) AS matched,
       sum(votes) AS votes
FROM presidential_votes
GROUP BY "Year", "State_Abbr"
