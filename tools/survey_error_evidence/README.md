# Evidence for errors in the federal election survey

`evidence.py` builds a spreadsheet that shows where wrong numbers in the Election Administration and Voting Survey come from: which ones the government's joining scripts made, which are already in the files of a single year, and which were filed that way. Its first tab explains the others.

## Run it

Download these files from the U.S. Election Assistance Commission and unpack the second:

- [EAVS_Time_Series_2004_2024.xlsx](https://www.eac.gov/sites/default/files/2026-09/EAVS_Time_Series_2004_2024.xlsx) (136 MB)
- [Files_for_Replication_Analysis.zip](https://www.eac.gov/sites/default/files/2026-09/Files_for_Replication_Analysis.zip) (117 MB), the joining scripts and their inputs

The list of moved rows is [`sources/survey_moved_rows.csv`](../../sources/survey_moved_rows.csv), which also corrects the survey table (verbatim copy of `eavs/assets/moved_rows.csv` from `eavs_clc` commit `76fff607eb821e8375d34ffe3c96a17d72e1ca0e`, SHA-256 `2b8a8c5633d2270d72d37e06deae1f0a9fad692c9d6b9133aaa332edbe354a7d`, MIT-licensed per `LICENSES/eavs_clc-MIT.txt`).

```sh
uv run --directory tools/survey_error_evidence python evidence.py \
  EAVS_Time_Series_2004_2024.xlsx "Files for Replication Analysis/Input Data" \
  survey_error_evidence.xlsx
```

Pass `--moved-rows PATH` to use another list.

Run unit tests:

```sh
TMPDIR=/private/tmp uv run --directory tools/survey_error_evidence --locked pytest -v
```

It takes about a minute and a half and prints the main counts.

## What it can't show

Tabs 5 to 7 name the office that a number most likely belongs to. That is worked out from other years or other questions. No state or office has confirmed it.
