-- Every number of every office in the survey that isn't marked as inconsistent or read as no answer, one to a line.
WITH cells AS (
  SELECT j.eavs_row_id, j."Year", j."State_Abbr", t."FIPSCode" AS office_code, t."Jurisdiction_Name" AS place_name, j.canonical_geo_id AS place_id, j.turnout_allmail,
         unnest(make_array({each number in timeseries: named_struct('question', '$c', 'number', j.$c)})) AS cell
  FROM jurisdictions j
  JOIN timeseries t ON t.eavs_row_id = j.eavs_row_id
  WHERE t."FIPSCode" IS NOT NULL
)
SELECT cells.* EXCEPT (cell), cell['question'] AS question, cell['number'] AS number
FROM cells
LEFT JOIN (SELECT DISTINCT eavs_row_id, question FROM survey_inconsistent_numbers WHERE level = 'office') marked
  ON marked.eavs_row_id = cells.eavs_row_id AND marked.question = cell['question']
-- What a question about "other" kinds holds changes from one survey to the next.
WHERE cell['number'] >= 0 AND marked.question IS NULL AND NOT regexp_like(cell['question'], '_oth[0-9]*$')
