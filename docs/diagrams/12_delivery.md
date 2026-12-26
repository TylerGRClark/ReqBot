# Delivery

How the checklist reaches an assessor.

```mermaid
flowchart TD
    GEN["Checklist building<br/>(its own diagram)<br/>read-only on the published records"]
    ENV[("Checklist<br/>items, summary")]
    GEN --> ENV

    subgraph OUTS["Ways to get it"]
        CLI["Command line<br/>csv, json, md, or xlsx to a file<br/>one section or the whole document"]
        BUN["Bundle: several publications<br/>in one workbook, with a contents sheet"]
        API["Web API and web UI<br/>csv, json, markdown, xlsx<br/>the preview hides context rows until asked"]
        MCP["MCP tool for AI assistants<br/>whole document or one section<br/>context rows listed apart<br/>no file export, no editing of assessor fields"]
        PUB["Public checklist service<br/>a PDF in, an Excel file out, nothing kept<br/>(its own diagram)"]
    end
    ENV --> CLI
    ENV --> BUN
    ENV --> API
    ENV --> MCP
    ENV --> PUB

    subgraph FILE["What an export contains"]
        X1["Spreadsheet: one row per item in document order,<br/>Ref, Tier, Requirement, Audit Question,<br/>Criticality (when rated), Status, Notes,<br/>Passage, Pages, Heads-up"]
        X2["CSV and JSON: every column with the stored values,<br/>including section, applies to and the trace IDs"]
        X3["Every cell that would start a formula<br/>(= + - @) is given a leading quote"]
    end
    CLI --> FILE
    BUN --> FILE
    API --> FILE
    PUB --> FILE

    subgraph ASSESSOR["Left for the assessor"]
        A1["Status (starts as not-started)"]
        A2["Notes (start empty)"]
    end
    FILE --> ASSESSOR

    classDef built fill:#d1fae5,stroke:#059669,color:#064e3b;
    classDef data fill:#fef3c7,stroke:#d97706,color:#78350f;
    classDef side fill:#e0e7ff,stroke:#4f46e5,color:#1e1b4b;
    class GEN built;
    class ENV data;
    class A1,A2 side;
```

One checklist, built the same way for every route.

Back to the [diagram index](README.md).
