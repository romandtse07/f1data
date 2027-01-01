---
name: find-f1-data
description: Find which f1data table, column or metric answers a question, and what it means, in OpenMetadata; when the search missed or a description misled, suggest better wording for approval, or file a request for data that isn't there. Use for "where is...", "which table has...", "what does this column mean", "how is ... measured", "this description is wrong or unclear", and "can we add a column or source for...".
---

# Find f1data tables and metrics, and improve their wording

Uses only the `openmetadata` MCP tools, so it works for people without access to the dbt project. If the
tools are missing, the server is stopped or nobody is logged in: say so, and point to "Start and stop" and
"From Claude Code (MCP)" in `openmetadata/README.md`.

## Find it

1. `search_metadata` matches keywords, not meaning: a whole question usually finds nothing. Search the two or
   three words that matter ("corner exit speed"), then other words for the same thing (overtake, pass,
   place gained). Try `entityType` `metric` first for "how much" or "how many", then `table`.
   Searches cover the gold tables and the metrics first (`personaScopeApplied` in the reply). If those don't
   answer it, search again with `ignorePersonaScope`, without asking: silver has what gold doesn't, such as the
   details of penalties and the FIA's documents. Do that at once for an all-time question (records, career totals,
   earlier seasons): gold has only the seasons with lap or pit data, silver's history tables have the rest. Columns (`tableColumn`) are only found that way too.
2. Read the best few with `get_entity_details` before answering. The caveats (what to filter on, what is left
   out) are in the descriptions.
3. Answer with the metric or table, the columns, what they mean and the caveats that matter for this question.
   Prefer a metric over working the same number out from columns, and `gold` tables over `silver`. If
   nothing fits, say that; don't stretch a near match.

Keep the person's question in their own words, and which searches missed. That is what better wording is
judged by.

## Suggest better wording

Offer this when the right thing was there but the question's words didn't find it, or when a description was
wrong, unclear or missing. When the data itself is missing, see "Request what isn't there" instead.

1. Check who is logged in with `get_user_context`. If it's a bot, stop: a bot's changes aren't held for
   approval.
2. Draft the new description. Keep everything true in the old one, caveats included. Work the missing words in
   as a normal phrase, not a list of keywords. Add only facts from OpenMetadata or the person; if you
   aren't sure, ask.
   Write symbols as they are: OpenMetadata may show `<` as `&lt;`, and that isn't part of the text.
3. Show the old and the new text, and send it only once the person agrees.
4. Send it with `patch_entity`, all changes to one table in one call:
   - table or metric: `/description`
   - column: `/columns/<position>/description`, counted from 0. Right before sending, read that position
     alone (`get_entity_details` with `columnOffset` and `columnLimit` 1) and check it's the column you mean:
     a wrong position changes another column.
   - `replace` when there is a description, `add` when there is none. Nothing but descriptions.
5. `_operation` in the reply must be `pendingApproval`. If it isn't, the text was published at once: tell the
   person approval isn't switched on (`openmetadata/README.md`, "Changing descriptions"), and offer to put the
   old text back.
6. The tools can't attach a comment, so give the person one to paste on the open task on that table's or metric's
   page, then stop there:

   > Asked: "<the question, in their words>". Searched: <the searches that missed>. <One line on why this wording.>

A second suggestion by the same person on the same table joins their first while that is open. If the table
changed in the meantime the approval is refused, and the suggestion has to be sent again: read the current text
first.

Never approve a suggestion yourself, and don't use the ingestion bot's token.

## Request what isn't there

For a column, table, metric or source that doesn't exist, after searching silver too (`ignorePersonaScope`). Write down
what is wanted, what question it should answer, in the person's words, and who asks. Show it, and file it
once they agree. The MCP tools can't, so it takes the repo:

```powershell
.venv\Scripts\python openmetadata\suggestions.py                       # is it asked for already?
.venv\Scripts\python openmetadata\suggestions.py request "<title>" --file <text file> --about gold.fact_laps
```

Write the text to a temporary file first, as PowerShell changes quotes and backticks in an argument. Run it from the
main checkout, which has `openmetadata/.env`, and leave `--about` out when no table or metric fits. The
script files it under an account of its own, so the text has to name who asks.

Without the repo, give the person the text and the link to OpenMetadata's description form for the nearest table,
`http://localhost:8585/request-description/table/<table FQN>`: paste it as the description, and assign it to the team
`wording_approvers`. It's read before anything is done with it, so it won't become the table's description.
