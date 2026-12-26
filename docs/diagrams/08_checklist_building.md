# Checklist building

How each row gets its citation, party, flags and passage.

```mermaid
flowchart TD
    REQ[("Published records file<br/>best tier available:<br/>gated, then enriched, then normalized")]
    CH[("Chunks file, beside it")]
    SIDE[("Side files (optional)<br/>draft questions, criticality scores")]

    subgraph MAPS["Read once from the document's own text"]
        M0["A stale heading path is rebuilt from the text<br/>(at read time; the file is not changed)"]
        M1["Heading map: paragraph number to title<br/>from numbered headings and run-in titles"]
        M2["Paragraph map: paragraph number to text"]
        M3["First chunk that holds a numbered paragraph<br/>(for opening pages)"]
        M0 --> M1
        M0 --> M2
        M0 --> M3
    end

    subgraph ROW["For each published record"]
        S0{"Has a requirement ID and a quote?"}
        SK["Skipped, counted in the log"]
        S1["Shown text: the explained text, else the root<br/>Locating text: the sentence itself, else the root"]
        S2{"Does the row sit in a table?"}
        T1["Cited by the table caption (Table 3.1)<br/>no party is read from the heading<br/>read straight from the document, never inferred"]
        C1["Citation, first that works:<br/>0. a clause row: its source_ref as found, marked (inferred)<br/>when source_ref_origin is number_above or section_path<br/>1. the extracted reference, if it is a paragraph number<br/>2. the number the quote itself opens with<br/>3. inferred, marked (inferred): the last paragraph number<br/>before the marked requirement in its passage<br/>4. the nearest numbered heading<br/>5. nothing numbered: Figure A3.1, or Front matter<br/>(shown to readers as Opening pages)"]
        C2["Under a document style the record also carries its<br/>exact paragraph (reference): it replaces a blank or inferred<br/>citation it agrees with, or a figure caption<br/>left over from earlier pages"]
        P1["Applies to: from the numbering<br/>the nearest numbered ancestor's title when it names the party<br/>A row with a dotted number never falls back to the section path<br/>No dotted number: the leaf heading, if it names the party"]
        F1["Hint flags, from the wording:<br/>starts_mid_sentence, list_item, table_fragment,<br/>no_stated_actor, applicability_statement,<br/>definition_or_description<br/>and labeled_unsure: the labeler said UNSURE"]
        PS1["Passage: the chunk's own text, quote marked with  >> <<<br/>the end of the previous chunk goes in front<br/>for a list item, a mid-sentence start, or a rule lead-in"]
        PS2{"Passage result"}
        PS3["no_passage flag<br/>(chunk missing)"]
        PS4["quote_not_located_in_passage flag<br/>(whole chunk shown, unmarked)"]
        PR["Parent paragraph: the nearest numbered ancestor present<br/>in the document, text cut at a word"]
        RR["Review reasons: no source reference, no section path,<br/>no page numbers, low confidence (when a record has one),<br/>profile mismatch"]
    end

    subgraph AFTER["Then, over all the rows (rules only, nothing removed)"]
        A1["Draft questions applied from the side file"]
        A2["Criticality band applied from its side file"]
        A3["Context rows marked: a bare heading or an example line,<br/>shown apart from the requirements<br/>(a row with a tier tag is always a requirement)"]
        A4["Heads-up: plain words on what to double-check"]
        A5["May be superseded: added where the publication's own<br/>guidance memorandum rewrites or deletes the paragraph"]
        A1 --> A2 --> A3 --> A4 --> A5
    end

    ENV[("Checklist<br/>items, summary counts")]

    REQ --> S0
    CH --> M0
    M3 --> S0
    S0 -->|no| SK
    S0 -->|yes| S1
    S1 --> S2
    S2 -->|yes| T1
    S2 -->|no| C1
    C1 --> C2
    T1 --> F1
    C2 --> P1
    P1 --> F1
    F1 --> PS1
    PS1 --> PS2
    PS2 -->|"no chunk"| PS3
    PS2 -->|"quote not found"| PS4
    PS2 -->|"found"| PR
    PS3 --> PR
    PS4 --> PR
    PR --> RR
    RR --> A1
    SIDE --> A1
    SIDE --> A2
    CH --> A5
    A5 --> ENV

    classDef built fill:#d1fae5,stroke:#059669,color:#064e3b;
    classDef drop fill:#fee2e2,stroke:#dc2626,color:#7f1d1d;
    classDef data fill:#fef3c7,stroke:#d97706,color:#78350f;
    classDef side fill:#e0e7ff,stroke:#4f46e5,color:#1e1b4b;
    class SK,PS3,PS4 drop;
    class REQ,CH,ENV data;
    class SIDE side;
```

No model is called when a checklist is built. A row with a flag or marked as context is still a row. The same citation is stored in the search index, so a search result and a sheet name a row the same way.

Back to the [diagram index](README.md).
