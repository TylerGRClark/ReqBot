# Measured quality

*Last updated 2026-12-29. Every figure below comes from a test or a count run against this repository's code, and names its source. These are small labeled samples, so read them as indicators, not guarantees. ReqBot's output always needs human review.*

## Finding requirements

Requirement finding is clause labeling (since 2026-10-23): rules cut each chunk into clauses at exact offsets, and a local model labels each clause. It replaced a method in which the model wrote a list of requirements.

### Current prompt and model (2026-12-29)

The prompt now counts a checkable statement with no command wording ("Access is removed when a member departs.") as a requirement, and the suggested model is `gemma4:26b`. Three publications never used in tuning (DoDI 8551.01, AFI 17-203, DAFI 90-802; 650 requirements, one run):

| Model and prompt | Requirements found | Missed | Rows matching nothing on the answer sheet |
|---|---|---|---|
| `ornith:35b`, earlier prompt | 86% | 92 | 29 of 527 |
| `gemma4:26b`, earlier prompt | 92% | 55 | 46 of 583 |
| `gemma4:26b`, current prompt | **94%** | **42** | 69 of 627 |
| 8B model (`llama3.1:8b`), earlier prompt | 94% | 37 | 151 of 718 |

Read these as indicators. The answer sheets were built by AI readers and checked by a second AI, not by a person. Matching is automatic, on shared wording. Tier tags, paragraph numbers and exact wording were not scored. They cannot be compared with the figures below, which were graded differently. The 8B model was not measured with the current prompt on these three; on six tuning publications the current prompt made it keep about a third more unmatched rows.

### Earlier prompt

The figures in this table were measured with the prompt used from 2026-10-23 to 2026-12-28.

| Test | Method | Recall | Precision |
|---|---|---|---|
| Sealed exam, 5 documents never used in tuning, 250 labeled requirements, 3 runs ([REPORT4](../eval/spike_results/clause_labeling/REPORT4.md)) | previous method (stored rows) | 78.0% | 67.8% |
| same | clause labeling, 35B model | **96.4%** | **91.0%** |
| same | clause labeling, 8B model | 94.8% | 73.4% |
| 74-obligation development set (REPORT4, regression check) | clause labeling, 35B model | 94.6% | 93.7% |
| Sealed set, AFI 17-203 and AFI 13-550, 172 labeled requirements ([PREREG7 report](../eval/clause_labeling/PREREG7_REPORT.md)) | clause labeling, 35B model | 97.7% | 90.9% |

Quote integrity: in these runs no row quoted text that was not in the document (quote errors: 0), because every row is a clause located at exact offsets in its chunk.

**Older figures you may find in the archive.** Early October 2026 development notes (`archive/PHASE45*`) report roughly 62 to 70 percent recall on the same 74-obligation set. That was the retired list-writing method. The same set scores 94.6% under clause labeling.

**Which model.** The guides' default setup (an 8B model) works and finds nearly as many requirements, but it adds many more rows that are not requirements (precision 73% against 91%). For best results set `extraction_model` to `gemma4:26b` (see above); the earlier-prompt numbers were measured with Ornith 1.5 35B-A3B (Q4_K_M, about 23 GB), configured as `ornith:35b`.

**Limits.** The truth in these tests comes from two AI labeler families plus 31 rulings by the owner, not a full human audit. Precision is measured against the agreed lists, so it is a lower bound. Units were paragraph-sized; whole-document behavior was tested once (one document, 59% of the added rows were real, just under the bar). Tables of controls are the weak spot (CNSSI 1253: 10 agreed requirements, precision 57.7%).

**PDF reader changed (2026-12-26).** The figures above were measured with the previous version of the PDF reading library. On 12 publications the new version gave 3,079 identical rows, 67 near-identical and about 220 found by only one of the two, each way. Recall and precision have not been measured again.

## Citations (counted 2026-11-13; not re-counted since)

The library then held 23 documents and 6,773 requirement rows; it is much larger now (more than 100 documents), and these percentages have not been measured again. A row's citation is read from the document's own numbering when the sentence carries a number, or worked out from the numbered text before it and marked "(inferred)":

| | rows | cited directly | marked "(inferred)" | blank |
|---|---|---|---|---|
| Air Force publications (15 documents) | 5,723 | 49% | 49% | 1.6% |
| DoD, CJCS, CNSS and NIST (8 documents) | 1,050 | 62% | 23% | 14.9% |
| All | 6,773 | 51% | 45% | 3.7% |

[Document styles](DOCUMENT_STYLES.md) make this exact for outline-numbered documents. In the five DoD and CJCS documents they were applied to on 2026-11-05, rows with a blank citation fell from 117 to 1 (CJCSI 6510.02G), 78 to 0 (DoDI 5200.01), 143 to 0 (DoDI 8410.03) and 21 to 4 (DoDI 5200.48), and all 233 inferred citations in DoDI 5200.48 and 64 in DoDI 8551.01 became exact paragraphs. Of more than 600 labels checked against an independent method (and by reading the pages wherever the two disagreed), one was wrong: a form page where the PDF reader files the enclosure title after the form's first items. Control documents (NIST 800-53 and 800-171, CNSSI 1253 tables) have styles built and tested on the PDF reader's output (682 of 682 sampled control IDs agree with the PDF text order) but are not yet applied to a live library.

## Search (measured 2026-12-20)

Live library: 120 documents, 98,669 requirements. Two small question sets (15 and 12 plain-English questions that ask for a specific number or interval; 29 answer keys in all), written by the project owner's assistant. Every answer key was read from the source PDF, not from ReqBot's extraction, and the scoring rule was fixed before running (a hit is the exact publication and paragraph number). The second set was written after the first and used only to confirm.

| Search setup | Right requirement first | In the top 10 | Mean reciprocal rank |
|---|---|---|---|
| Before 2026-12-20 (re-ranker judged against the rewrite's keyword expansion) | 17 of 29 (59%) | 24 of 29 | 0.68 |
| Re-ranker judges against the question as asked | 23 of 29 (79%) | 26 of 29 | 0.85 |
| Without the re-ranker | 13 of 29 (45%) | 21 of 29 | 0.54 |

Searches take about 4 to 5 seconds on the reference machine (RTX 3070, re-ranker kept loaded on the GPU). With the re-ranker on the CPU (GPU full) they take 14 to 20 seconds. Limits: two small sets in one question style; keys exist only for the requirements asked about; air-gapped speed and accuracy on other styles of question (acronyms, control IDs, vague topics) are not covered by this table.

## Hidden-text check

Run on 2026-12-18 over the 97 PDFs in the library inbox (`python -m pipeline.hidden_text`, read only, inside a sealed container): 94 clean, 3 flagged, and all 3 look harmless on inspection: form labels placed
just past the page edge (dafi36-2110, page 536), one stray white character (dafman36-3805, page 85), and rows of dotted lines on table-of-contents pages (dafman_32-7002). With the default hold
policy those three would each need one approval. No size threshold is applied: a short injected phrase is only a few dozen characters, so a threshold would give an attacker a safe size to hide in.
Nothing was found that was an attack, which is expected for public regulatory documents; the check's detection of real tricks is covered by hand-built test files, not by this library run.

## Not measured

- Time saved in an audit. No timing study has been run.
- Use by people other than the owner.
- Search ranking as a published figure. An optional re-ranker improved ranking in internal tests; the numbers are in the project notes, not in this repository.
- Behavior on documents of types not listed above.
