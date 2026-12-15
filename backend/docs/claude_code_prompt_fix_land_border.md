# Fix: land-border tests come back empty or wrong (tests 2, 3, 4, 8, 9, 11)

Context: the Dixon Technologies run (L32101UP1993PLC066581, run dfde48f7-…) scored 12/50 on land border.
The information is public and a manual check gets 46/50. Read that run's `evidence.json` and `events.jsonl` first. They show the causes below.

## What went wrong in that run (verify each one in the files)

1. **The ownership agent is overloaded.** One call covers 11 tests. It used 4 web_search calls and 0 web_fetch calls, then stopped. It sent back only `holder.pct:Promoters = 28.498` and `pn3.country = China`, and gave no value for `parent.country`, `ultimate_parent.country` or `control.appointer_country`.
2. **Test 8 is Unresolved even though the shareholding was found.** `ev_ownership` needs `holder.country` for each holder. Because the agent sent no country, the code says "no holder's country was found" and the test drops to Unresolved. That also turns test 11 into "Not available" through `ev_senior`.
3. **Test 2: the GLEIF result isn't used.** GLEIF returned `gleif.parent.exception`, but no step looks for the public statement that the company has no holding company. A listed company with individual or family-trust promoters says this in its annual report and its MGT-7.
4. **Test 3 counts a downstream JV as control over Dixon.** `pn3.country = China` came from news about the Dixon–Vivo JV, where **Dixon is the parent**. The rules say the bidder's own subsidiaries and JVs don't count. Nothing in the evidence records which direction the relationship runs.
5. **Test 4: the agent never searched it.** The only evidence is the NIC code, so the test gets 0.5. Dixon's BRSR, annual report and website list its manufacturing plants.
6. **Test 9 has no input.** No `director.nationality` or `control.appointer_country` values came back. Also, the Zaubacorp director list is stale: it includes former directors Poornima Shenoy and Manuji Zarabi and leaves out current directors.
7. **The notes are misleading.** "Not published on open sources. Needs company_data_api (NOT_CONFIGURED)" appears even when free public pages hold the answer and the agent simply didn't look.

## Changes

### A. Split the ownership agent into two lanes (app/agents/keys.py, prompts.py, runner.py)
- `ownership` covers tests 2, 8, 10, 11 and 12: parent company and shareholding.
- `control` covers tests 3, 4 and 9: layers, manufacturer or trader, board control.
- Both run after the registry and directors agents. Give each lane its own budget of 8 searches and 6 fetches. The prompt must say: "Fetch at least 2 of the pages you find. Don't answer from search snippets alone."
- **Listed companies** (CIN starts with `L`): look up the NSE/BSE symbol (from the registry findings or a search for `"<name>" NSE symbol`). Then pass these known URLs into the message so the agent fetches them directly: the shareholding page on screener.in, trendlyne.com, upstox.com and marketsmojo, the company's investor-relations page, and the latest annual report or BRSR PDF on nsearchives.nseindia.com or bseindia.com. Exchange PDFs are GOVERNMENT class (filings). The aggregator pages are PUBLIC.
- **Unlisted companies**: keep the current tofler/zauba/news path.

### B. Shareholding schema and scoring for test 8 (prompts.py, oem_scoring.ev_ownership)
- The agent reports **category rows** as well as named holders:
  `holder.pct:<category>` and `holder.country:<category>`, where category is one of `promoters`, `fii_fpi`, `mutual_funds`, `other_dii`, `retail_and_others`.
  It also reports every named holder at 5% or more, for example `holder.pct:PSV Family Trust`.
- Country rules in code, not inferred by the model:
  - Mutual funds, other DIIs, and resident retail → India.
  - Promoters → India when every named promoter is an Indian individual, Indian trust or Indian company. Otherwise use each promoter's own country.
  - FII/FPI → `foreign_unknown`.
- **Worst-case rule.** If land-border holdings plus all `foreign_unknown` holdings come to 25% or less, the test **passes**, because even if every foreign holder were from a land-border country the total would still be within the limit. Write the note that way, for example: "Foreign holders total 18.96%; even if all were land-border, that is below 25%."
- Only when the worst case is over 25% and countries are unknown does the result stay Unresolved, or drop to the single-source level.
- Two public sources giving the same category figures (within 0.5 percentage points) count as full evidence. An exchange filing alone also counts as full evidence (GOVERNMENT).

### C. Parent company for test 2 (ownership prompt and ev_country)
- Ask for `parent.country = "none"` only when a source **states** there is no holding company: "The Company does not have any holding company" in the annual report or MGT-7, or promoters who are all individuals or family trusts on the shareholding page. The agent quotes that line as the evidence.
- A GLEIF reporting exception on its own stays supporting evidence only. Count it as an agreeing source only when at least one public page also says "none".

### D. Relationship direction for test 3 (control prompt and ev_country)
- Every `layer.*` and `pn3.*` finding must include `direction`, either `upstream` (owns the bidder) or `downstream` (owned by the bidder: its subsidiary or JV).
- Only `upstream` rows affect the score and the hard flag.
- `downstream` rows with a land-border partner go into `review_note`, for example "Bidder holds 51–74% of JVs with Chinese partners (Vivo, HKC, Longcheer); not a control path into the bidder. If the GeM seller is one of these JVs, rerun the checks on it." They never set the test to Mismatch or 0.
- When no upstream land-border layer is found and the top holders are Indian (from test 8), test 3 passes at the level of those sources.
- A "Mismatch" badge must never come from rows that point in different directions.

### E. Manufacturer or trader for test 4 (control prompt)
- Required queries: `"<name>" manufacturing facilities plants`, and `"<name>" BRSR number of plants` for listed companies. Also fetch the company website's "manufacturing" or "about" page.
- Report `business.nature` together with the exact line that supports it, for example "7 national plants" from the BRSR. One exchange filing gives full evidence, and two public pages give full evidence. The NIC code stays as a fallback hint only.

### F. Board control for test 9 (control prompt and ev_control)
- Take the **current** board from the company's own board page or its latest exchange filing, and prefer these over Zaubacorp. Drop any director the company page doesn't list.
- Set `control.appointer_country` from facts only. Example: the largest holder group is the Indian promoters (from test 8), and the Chairman or MD is a promoter or an Indian national according to a filing. Then the value is `India`, with both sources cited.
- Report `director.nationality` only when a page states it. Never infer nationality from a name or a university. If an independent director's nationality is unknown, the test still passes on the appointer rule, with a note.

### G. Notes (note_writer.py, config/note_templates.json)
- Mention a paid tool only when the test **can't** be answered from public sources: Annexure III (test 7) and BEN-2 (test 12).
- For every other Unresolved test, the note reads: "Not found on the pages checked: <domain1>, <domain2>." Read the domains from the run's events.

### H. Debugging aid
- For each agent, add the queries it ran and the URLs it fetched to `events.jsonl` (`metadata.queries`, `metadata.fetched`), so an empty result can be traced.

## Tests (no live calls)
- Add a replay fixture for Dixon built from public facts:
  - shareholding Sep 2026: promoters 28.50, FII 18.96, MF 19.26, other DII 9.45, retail 23.83 (screener and upstox)
  - PSV Family Trust 15.54% (Indian)
  - GLEIF parent exception
  - a downstream JV row: Vivo and HKC with China as partner country and `direction=downstream`
  - BRSR: 7 plants
- Expected results: tests 1, 2, 3, 4, 8 and 9 at full marks; tests 5, 6, 10 and 11 Not applicable (full marks); tests 7 and 12 Unresolved. Total 46/50, no hard flag, and test 3 carries a review_note.
- Unit tests:
  - Worst-case rule: FII 30% unknown fails to pass; FII 18% unknown passes.
  - A downstream China JV does not trigger and does not set Mismatch.
  - An upstream Hong Kong parent at 60% triggers the hard flag.
- Don't run live tests, don't use mca.gov.in, don't change the Excel export, and don't commit.
