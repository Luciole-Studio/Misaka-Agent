# Misaka joint pilot implementation plan

> **For agentic workers:** use the approved implementation sequence in the selected execution workflow. Steps use checkbox lists for tracking.

**Goal**  Deliver a local research desk where a chosen question from the reader leads to a verifiable, editable answer and Word copy.

**Architecture**  Keep the two repositories. Python owns local state, authority, evidence, costs and model requests. Expose additive versioned operations to the browser and desktop client. Preserve legacy research data and the CLI.

**Tech Stack**  Existing Python and SQLite, Starlette, React and TypeScript, Electron and Playwright.

**Spec**  Adjacent spec/Misaka_Joint_Design.md §§2.4, 6.6, 10 and spec/Misaka_Acceptance.md. Approved December 13, 2026.

## Global constraints

Isolated git copies only. No access to live user projects in testing. No external provider calls on user data or unbudgeted paid runs. Replays read copies. Preserve committed releases, old sessions, owner and author choices. Keep the full feature inventory separate from tests passed.

## A. Baseline and coordination

- [x] Restore the verified 180-file V3 delta and compare the desktop merge with the 13 overlapping paths. Exercise loading the combined research workflow before and after conflict resolution. Retain profile gating, session restrictions, tracker and findings hooks, from_run, clarify, and pending mode checks.
- [x] Test old mode values and standard 0/1, no roster, expired grants, stale model and duplicate start. Keep v1 records readable. The new desk requires a bounded plan before generation and binds input versions.
- [x] Run the service contract suite, affected CLI tests and web checks, record exact outcomes.

## B. Reading and outcomes

- [x] Use the six-page acceptance sample. Test opening, no selection, one-question submission, edited annotation, version conflict, result backlink and restart. Read metadata and page layers from existing workspace sources, project only authorized rows for each turn, persist frozen handoffs and issue disposition in the service.
- [x] Exercise independent and ordinary input with two separate captures. Separate cold reader assignment from ordinary followup. Require confirmed models and grants, enforce maxima before dispatch, handle interruption and closure.
- [x] Wire the same data into the original research UI, native local server and an offline practice workflow. Test normal navigation and refusal cases.

## C. Research quality and writing

- [x] Replay V3 restricted delivery with candidates 07, 08, deep 09 and empty report. Test no loss of verified content, no ungrounded claims, monotonic treatment of objections. Limit changes to relevant core/research report, verification, adjudication and bundle modules.
- [x] Replay the archived draft stall with isolated reads and a no-provider fixture. Distinguish repeated reads from useful rechecks. Bound drift and preserve content at checkpoints.
- [x] Reject stale draft writes. Verify selection, revision, marked draft export and independent docx copy by reading the actual file.

## D. Build, recovery and evidence

- [ ] Test the web client with the real local HTTP server and deterministic isolated model. Run the desktop suite and package when toolchain permits.
- [ ] Measure regressions against base where needed. Compile a receipt for each tested scenario and note any missing provider or native installation evidence. Retain local artifacts and review changes before reporting.

## Review focus

J01 concurrent approval, J04/05 private note plus scope leakage, J07 premature exposure, J09 false completion, J13 stale acceptance and J21 exhausted budget. Fail closed for unsupported actions.

## Candidate evidence

The local GUI commit fdf737e3a04f9d8288558df37f8e0e935208b7b0 passed five Playwright flows with the paired service, 24 browser/unit checks, 33 desktop tests and the native health probe. Combined tests ran before the last focused desk regressions. Record final package checks separately so the receipt can bind both immutable commits. See docs/joint-pilot.md for instructions and remaining limits. No distribution is authorized.
