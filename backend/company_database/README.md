# Company database (level 3)

One file per company: `<CIN>.json` = Probe42 comprehensive-details response, stored exactly as received.
Level-3 analysis reads these files instead of calling the Probe42 API (`LEVEL3_SOURCE=database`, the default).
A CIN that is not here is reported as an evidence gap, never as a mismatch. Add companies with
`python backend/scripts/import_company_json.py <file.json>`. Set `LEVEL3_SOURCE=database_then_api` to call the live API for missing ones.
The files hold third-party licensed data about companies and named directors: keep this folder out of public repositories.
