# Checking research evidence

Use the exact run ID from [research history](research.md) to check the material on this computer.

```sh
misaka research verify r_0123456789
misaka research verify r_0123456789 --json
```

Verification reads the Board and the run's project. It checks saved file identities, locators,
quotations and declared calculations. It makes no model requests, never runs the researcher's
scripts and leaves approvals, settlements and saved reports unchanged.

The JSON field `recorded_quality` preserves the report's original grade. `quality` describes the
current check. Missing or changed evidence can affect this check after publication. A `verified`
result covers the checks performed. Review the inference, the suitability of the sample and the
choice of sources separately. `limited` means the available evidence has limitations.
`unchecked` covers runs without a recorded assessment. `needs_revision` identifies a problem that
requires attention. Inspect `issues`, `sources`, `calculations` and `corrections` for the details.
The command exits with 1 for `needs_revision`, 2 for an unavailable run or Board, and 0 otherwise.
Check the quality field before treating a run as verified.

## Recording a finding

Keep one citation per locator. Give the project-relative `source_file` such as
`sources/edition-2.txt#L18-L22`, or an indexed `doc_id` and a one-based `page`. Use `printed_page`
for the page number printed on the document. A `quote` should be the source's own words.
Put a paraphrase in `text`. Use `version`, `table`, `row`, `column`, `unit` and `sample` to preserve
the meaning of a number. Set `author_reported` for a value available only in the source's report.
Keep original scans, text transcriptions and revised editions available as separate files.

For example, this finding uses a CSV with columns `region` and `count`, with two region-1
observations of 9 and 11. In a card finding, `calculation` is JSON encoded as a string.

```json
{
  "text": "The mean count in region 1 is 10.",
  "claim_type": "calculation",
  "source_file": "sources/observations.csv",
  "sample": "Region 1, observations with a count",
  "calculation": "{\"op\":\"mean\",\"field\":\"count\",\"where\":{\"region\":1},\"expected\":10,\"tolerance\":0.001}"
}
```

To correct an earlier finding, add a new one with its own supporting source,
`supersedes` set to the earlier finding ID and a `correction_reason`. Explain the change in
source, computation or interpretation. A correction needs a current, fingerprinted source.
The earlier finding remains in the history.

## Built-in calculations

Set an absolute `tolerance` in the output unit. It defaults to zero. A result without an
`expected` value is computed without a comparison. An inline list of `values` checks arithmetic
on the declared operands. Independent recalculation from rows requires a fingerprinted file.

| Operation | Rule |
|---|---|
| `difference`, `ratio` | First value minus or divided by the second. |
| `growth` | Percent change from the first value to the second. |
| `percentage_points` | Set `input_unit` to `fraction` for proportions or `percent` for displayed percentages. The default uses fractions from 0 to 1. Use 0.059 for 5.9%. |
| `convert` | Multiply one value by `factor`. |
| `sum`, `mean`, `variance`, `stddev`, `stderr` | The last three use sample variance. The standard error is for the mean. |
| `did` | Mean change in group 1 minus mean change in group 0, with a Welch standard error. |
| `ols` | Regress the change on an intercept, group indicator and optional controls. The reported statistic is the group coefficient with the conventional homoskedastic standard error. |

Use numeric fields in UTF-8 CSV with unique headers, or a fixed-width layout with
`columns` such as `{"state":[1,1],"income":[3,10]}`. Positions start at 1 and include both ends.
Use `where` for equality filters and `required` to intersect nonmissing fields. Blank values,
`.`, `NA`, `N/A` and `null` count as missing. Inspect the returned exclusion counts,
sample and source digests, actual sample size and algorithm version. A sample digest identifies
the selected row positions for that input file.

For a two-wave table, the following calculation takes changes in hours. The closure rule
sets second-wave hours to zero for a permanently closed unit. Only the named second-wave wage
requirement is waived in those rows. Omit the rule if closures have a different meaning.

```json
{
  "op": "ols",
  "group": "treated",
  "before": {"hours_1": 1},
  "after": {"hours_2": 1},
  "required": ["wage_1", "wage_2"],
  "closed": {"field": "status_2", "equals": 3, "exempt": ["wage_2"]},
  "controls": ["company_owned"],
  "categorical": {"chain": [2, 3, 4]}
}
```

The group field must be 0 or 1. Each wave is a weighted sum of its named columns.
Each listed category supplies one indicator. Leave the reference category out of the list.
The built-in checker accepts at most 16 MiB, 100,000 rows and 16 numeric or indicator controls.
Keep the input data, source code, dependencies and instructions for other methods with the
research artifacts. The normal execution permissions apply to those scripts.

## Cost and revisions

Start with `misaka research --diagnostics "question"` when you need request-level comparisons.
Use the same profile and run ID when inspecting the result.

```sh
misaka trace analyze r_0123456789 --by phase
misaka trace analyze r_0123456789 --by card
misaka trace analyze r_0123456789 --by context --json
misaka usage --run r_0123456789
```

The analysis groups logical requests by ID. It shows confirmed uncached input, cache reads, output,
missing receipts and observed reasoning. Reasoning is part of output. Keep missing or conflicting
receipts separate from zero usage. The component estimates use serialized byte lengths on the
Chat Completions path. They are useful for locating repeated material. Use provider receipts for
totals. A parent request can include a summary call. Exclusive durations subtract the union of
measured child intervals. Independent parallel calls can still overlap.

Use `misaka_research_view` with a specific node, card or finding ID. The workspace overview
returns a cursor for longer results. Keep the same filters and version while paging. A retained
version can be used to poll for additions and removals. An unavailable snapshot requires a full
refresh. For document navigation, `doc_find` accepts up to eight queries and `doc_read` up to
eight ranges. Use `repeat=true` to reopen an identical recent result.

During final revisions the coordinator can consult the available read-only evidence tools.
The report command applies edits to the identified version and records how each numbered
objection was resolved. A one-based line number can disambiguate repeated lines. A different
submission of the same review requires fresh adjudication. After two failed correction rounds
the candidate stays in the journal and the delivered report identifies outstanding limitations.
Run `misaka research verify RUN_ID` to check the recorded sources and calculations again.

Use `retain_resolutions=true` on a repair only if the earlier decisions and explanations still
apply to the same review submission. List changed decisions by issue number. Every revised
passage still needs its own exact text and source. The limited report keeps selected original
extracts and source-backed results. A calculation on supplied operands can be arithmetically
correct with the wrong inputs. The verifier distinguishes those operations from an independent
run on the rows of the original table.

Contact turns requested by a research card keep separate sessions for each paying task and
generation. The Board, session usage and provider trace can be compared by run ID. Missing
provider receipts, unrecorded historical contact turns and delayed settlement can leave gaps.

For a cross-document calculation, register each original quotation as a fact on the same card.
Use the exact locators in operand order. Each statement remains bound to the saved digest.
For instance, given the literal quoted percentages `16.91%` and `14.28%` in two files, use

```json
{"op":"percentage_points","input_unit":"percent","values":[16.91,14.28],"operand_sources":["sources/late.txt#L3","sources/early.txt#L3"],"expected":2.63,"tolerance":0.001}
```

This tests the stated arithmetic and locates the inputs. Check that both groups have the same
definition and that the comparison answers the question before drawing a conclusion.

When an upgrade is accepted with automatic plan approval, the first expansion can open only
the recorded upgrade options. Additional root proposals stay in the record with reasons for
leaving them unopened. A manually approved plan can be broader. Subsequent investigations
use the deep research settings and the existing budget.
