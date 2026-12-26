# Public checklist service

How a PDF from a calling server becomes an Excel checklist, and what is kept (nothing).

```mermaid
flowchart TD
    CALLER["A calling server<br/>a customer's site, or our own gateway<br/>(it signs its own users in; ReqBot never sees them)"]
    KEY{"Service key valid?<br/>read on every request"}
    REF1["Refused: 401 wrong or missing key<br/>403 no key has been created"]
    UP{"Upload checks<br/>a real PDF, size cap, 100 pages at most<br/>fewer than 5 waiting, one per person per key"}
    REF2["Refused with a code and a fixed sentence<br/>nothing is stored"]
    CBCHK{"Callback asked for?<br/>https, a host listed for this key"}
    REF3["Refused: 400"]
    SCRATCH[("Private scratch folder<br/>owner-only, unguessable name<br/>the file name is not kept")]
    TICKET["Ticket returned: long and random<br/>only its digest is stored<br/>works only with the key that made it"]
    QUEUE["Job queue: one job at a time<br/>shared with admin ingests"]
    RUN["Pipeline with no indexing and the sealed reader forced on<br/>then the checklist is built"]
    HID{"Text a reader cannot see?"}
    REF4["Failed with a plain reason<br/>never held: nobody is there to approve"]
    XLSX[("Excel file<br/>everything else is deleted")]
    STATUS["Status, polled with the ticket<br/>queued: place in line and a rough wait<br/>running: step, percent, time left<br/>ready, failed or expired"]
    DL["Download: once<br/>then the folder, the record and the log are deleted<br/>a second request is a 404"]
    SWEEP["Swept after an hour if nobody collects it<br/>(on a timer of its own, while jobs run)"]
    CB["Callback: one POST, a five-second limit<br/>only the caller's own reference and the state<br/>no redirects, never the ticket or any content"]

    CALLER --> KEY
    KEY -->|"no"| REF1
    KEY -->|"yes"| UP
    UP -->|"no"| REF2
    UP -->|"yes"| CBCHK
    CBCHK -->|"no"| REF3
    CBCHK -->|"yes or none"| SCRATCH
    SCRATCH --> TICKET
    SCRATCH --> QUEUE
    QUEUE --> RUN
    RUN --> HID
    HID -->|"yes"| REF4
    HID -->|"no"| XLSX
    TICKET -.-> STATUS
    XLSX --> STATUS
    REF4 --> STATUS
    STATUS --> DL
    XLSX --> SWEEP
    XLSX -.-> CB
    REF4 -.-> CB

    classDef built fill:#d1fae5,stroke:#059669,color:#064e3b;
    classDef drop fill:#fee2e2,stroke:#dc2626,color:#7f1d1d;
    classDef data fill:#fef3c7,stroke:#d97706,color:#78350f;
    classDef note fill:#e0e7ff,stroke:#4f46e5,color:#1e1b4b;
    class REF1,REF2,REF3,REF4 drop;
    class SCRATCH,XLSX data;
    class CALLER,CB,SWEEP note;
```

Nothing from this path is written to the library or the search index. The upload page a person sees belongs to whatever calls this service (our own gateway, or a customer's site) and is not part of ReqBot.

Back to the [diagram index](README.md).
