# Criticality rating

A rough hint about what to look at first. It is written beside the draft questions and never changes a row.

```mermaid
flowchart TD
    subgraph WRITE["Writing (the questions command; skipped with --no-criticality)"]
        C0{"Did the questions job withhold a question<br/>from this row, or answer null?"}
        C0a["No score"]
        C1["Three wordings of the same prompt:<br/>an impact scale based on FIPS 199,<br/>the publication's name, the requirement"]
        C2{"Does the model server give<br/>token probabilities?"}
        C3["Score 1 to 5 from the probabilities<br/>of the first answer digit"]
        C4{"An OpenAI-style server?"}
        C5["Asked for a number 0 to 100 instead,<br/>put on the 1 to 5 scale"]
        C6["No scores: a score is never guessed"]
        C7["The mean of all three is saved;<br/>fewer than three is not saved"]
        SIDE[("Criticality side file")]
        C0 -->|yes| C0a
        C0 -->|no| C1
        C1 --> C2
        C2 -->|yes| C3
        C2 -->|no| C4
        C4 -->|yes| C5
        C4 -->|no| C6
        C3 --> C7
        C5 --> C7
        C7 --> SIDE
    end

    subgraph READ["Reading (every time a checklist is built, no model)"]
        R1{"Saved score still matches the row,<br/>and the row is not withheld?"}
        R1a["No rating shown"]
        R2["Rank the scored rows of this one document"]
        R3["Critical: top 5 percent<br/>High: next 20 percent<br/>Medium: next 35 percent<br/>Low: the rest"]
        R1 -->|no| R1a
        R1 -->|yes| R2 --> R3
    end

    SIDE --> R1

    classDef ok fill:#d1fae5,stroke:#059669,color:#064e3b;
    classDef drop fill:#f3f4f6,stroke:#6b7280,color:#374151;
    classDef data fill:#fef3c7,stroke:#d97706,color:#78350f;
    class C3,C5,C7,R3 ok;
    class C0a,C6,R1a drop;
    class SIDE data;
```

Only the word is shown, never the number. It ranks rows within one document, so one document's Critical rows are not comparable to another's. It is a filter for where to look first, not a severity rating.

Back to the [diagram index](README.md).
