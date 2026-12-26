# Roadmap: planned, not built

What is planned, kept apart from what runs.

```mermaid
flowchart TD
    CA["Context attaching<br/>built"]
    KIND["Kind<br/>a label for what sort of statement each row is<br/>rules built, used to decide which rows get a draft question;<br/>a pipeline step of its own is a proposal"]
    SCR["Screening on the explained text<br/>flag instead of reject<br/>not built"]
    FC{"Faithfulness check<br/>14B model: does the explained text still<br/>mean what the root means?<br/>not built"}
    RP["Repair<br/>one attempt, the model sees everything about the row<br/>not built"]
    RC{"Re-check<br/>the same check on the repaired text<br/>not built"}
    TF["Totals and final file<br/>built"]

    CA --> KIND
    KIND --> SCR
    SCR --> FC
    FC -->|"ok"| TF
    FC -->|"flagged"| RP
    RP --> RC
    RC -->|"kept, and flagged if it still fails"| TF

    RES["Model picks for prose documents<br/>not built: waits for rebuilt test groups"]
    DUP["A count of merged duplicates on each record<br/>planned, not recorded today"]
    ACCT["Customer accounts, a separate collection for each customer's uploads<br/>parked: the public checklist keeps nothing, so it does not need them;<br/>they need a sign-in design of their own"]

    classDef built fill:#d1fae5,stroke:#059669,color:#064e3b;
    classDef planned fill:#f3f4f6,stroke:#6b7280,color:#374151,stroke-dasharray: 5 5;
    class CA,TF built;
    class KIND,SCR,FC,RP,RC,RES,DUP,ACCT planned;
```

Green boxes run today and are shown only to place the rest. No dashed box runs in the pipeline. Tagging, requirement types, generated descriptions, the description check and the confidence score were removed or turned off in October 2026 and are not planned.

Back to the [diagram index](README.md).
