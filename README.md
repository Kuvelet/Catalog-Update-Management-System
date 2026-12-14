# Catalog Update Management System

**A Windows application that imports changed automotive parts files, verifies the result of each import and emails the catalog team a summary with the reports attached.**

In one scheduled run, the system returned a valid ZIP archive containing the exact file submitted. The automation kept waiting. Several minutes later, the same archive gained an error report that flagged the file for review. Accepting the first ZIP would have left the team without that information.

## The business problem

Catalog teams send updates such as new parts and links between equivalent part numbers to a product information management (PIM) system. The system processes each file in the background. It can accept an import, create a result archive and finish writing its error report at three different times.

The person responsible for the update needs to know which files changed, whether each result belongs to the submitted version and which files need attention. They also need to know when an import could not be verified at all. Those situations call for different follow-up.

## What I built

I extended a scheduled Python import into a shared Windows application called **Delta Daily Import**. The weekday schedule and the **Run Automation** button use the same import code and processing history. Users can choose who receives a manual run's results, close the app after submission and return to review progress or find a file's report.

![Delta Daily Import moves through three files. The first two finish cleanly. The third waits for its error report and finishes with processing errors.](assets/import-review.gif)

*The actual Windows interface is shown in an offline replay. Processing and report availability are simulated from a recorded run. Waiting is shortened, log messages are condensed, and identifying details and dates are changed. No import or email was triggered for the recording.*

[Watch the MP4](assets/import-review.mp4) · [Inspect the wait for the report](assets/waiting.png) · [Read the final result](assets/result.png)

## How it works

1. **Request a run.** Windows Task Scheduler submits a request at 7 pm on weekdays. The app can also submit one on demand. A worker on one Windows computer handles one request at a time. A scheduled request can wait behind an active manual run.
2. **Check the three inputs in order.** The public names are `Flip.flip`, `PartAdd.part` and `Interchange.interchange`. The importer compares each file's last modification time with its saved processing record. An unchanged file is skipped without copying or opening a browser. A missing file stops the run.
3. **Submit the changed file.** The importer copies it to the PIM staging folder, compares the source and copy sizes and calculates a SHA-256 fingerprint of the copy. It uses the PIM test site's browser interface and waits for **Starting Report Call** to confirm submission.
4. **Verify the returned file.** The importer looks for a recent ZIP whose size and modification time remain stable across two checks. It verifies the enclosed input by name, size and fingerprint, checks the integrity of the entire archive and requires the matching `.error` report inside that same ZIP.
5. **Decide what happens next.** In this report format, exactly one row means the file processed cleanly. Zero or multiple rows flag processing errors. Both outcomes update the saved timestamp and allow the next file to start. If a verified result is still unavailable after 12 hours for that file, the run stops before submitting anything else.
6. **Deliver the results.** The app makes verified ZIPs available by run as each file finishes. The importer emails a summary and attaches the verified results. An all-skipped run sends a summary without generating new reports.

### Who receives each outcome?

| Email subject prefix | What happened | Who receives it |
| --- | --- | --- |
| `SUCCESS` | The run finished without processing errors. This includes an all-skipped run. | Scheduled recipients or the list selected in the app |
| `FAILED` | The run finished and at least one report flagged processing errors. | The same completion recipients |
| `AUTOMATION FAILED` | The import workflow encountered an exception, such as a timeout waiting for the required report. | The automation owner only |

The distinction matters when deciding whether to inspect catalog data or investigate the automation. A **FAILED** email can accompany a complete set of verified reports.

## Technologies and system design

```mermaid
flowchart TD
    A[Windows desktop app] --> Q[Shared request queue]
    B[Weekday schedule] --> Q
    Q --> W[Single Windows worker]
    W --> I[Python importer]
    I <-->|Check and save file timestamps| S[Processing history]
    I -->|Submit changed file| P[PIM test system]
    P -->|Result ZIP| V[Archive and report checks]
    V -->|Verified files| R[Reports by run]
    V -->|File outcomes| M[Outlook summary or owner alert]
    W -->|Run status and log| A
    R --> A
```

| Technology | Responsibility |
| --- | --- |
| C# and .NET 8 Windows Forms | Desktop controls, live log, previous runs and links to report files |
| Python and Windows Task Scheduler | Scheduled submission, request handling, file history and import sequencing |
| Playwright and Chromium | Browser sign-in, import submission and confirmation |
| Python standard library | SHA-256 fingerprints, ZIP integrity checks, report parsing and structured status files |
| Outlook and pywin32 | Completion messages, report attachments, signature handling and owner alerts |

**Preventing repeat imports.** The worker handles requests in sequence so that two runs cannot act on the same saved timestamp at once. The browser can make up to three attempts to confirm submission. A lost confirmation can still cause a duplicate. After confirmation, a failed screenshot is logged without resubmitting the file.

**The app can close while processing continues.** A separate process runs the importer. The app reads its saved status and log. A user can reopen the app, select a previous run and use **View files** to locate the matching ZIP. A confirmed reset while idle backs up and clears the skip history for the next run.

## My contribution

I defined the file order, the rules for skipping files and accepting results, and how to distinguish processing errors from automation failures. I specified how the desktop app should work alongside the daily schedule, including live progress, per-run recipients and a shared processing history. I used coding assistance to implement and refine the integration and checked its behavior against run logs and returned archives.

The existing PIM system processes the catalog data and produces the ZIPs and error reports. Outlook delivers the messages. My work connects those systems, verifies their outputs and presents a file-by-file result to the team.

## Results and practical value

The run shown above processed all three files. The first two finished cleanly. The third demonstrates why the workflow treats submission, verification and processing as separate decisions.

| Elapsed time | What the automation observed | Decision |
| --- | --- | --- |
| 3 min 14 sec | The third ZIP passed its integrity check and contained the exact submitted file. The error report was missing. | Keep waiting and leave the file in progress. |
| 6 min 51 sec | The archive had changed. After another stability and content check, the report was present with two rows. | Record a completed import with processing errors. |
| 6 min 53 sec | All three files had results. | Send the completion recipients a `FAILED` summary with three ZIPs. |

The final screen shows **three processed, one with processing errors and zero automation failures**. Selecting **View files** for the third input highlights its ZIP in Windows Explorer. A later run skips the same file version unless its modification time changes or the processing history is reset.

## Current scope

The application handles three defined inputs in a PIM **test environment**. It identifies files that need review. The catalog team investigates the underlying records and makes corrections. Timestamp comparison assumes the source publisher updates the modification time when the content changes.

The deployment relies on one Windows worker, a trusted shared folder, an authorized PIM session and a configured Outlook profile. If the worker stops before the importer starts or Outlook is unavailable, the owner may need to consult the saved status and logs. The public source preserves the workflow with private names, credentials, endpoints, records and deployment settings removed or replaced.

## Technical review

Start with [the implementation guide](docs/technical-review.md) for the request lifecycle, recovery behavior, deployment boundaries and isolated verification checks.

| Review question | Source |
| --- | --- |
| How do manual and scheduled requests reach the same worker? | [Windows client](AppSource/Program.cs), [scheduled entry point](Worker/submit_scheduled.py) and [worker](Worker/delta_worker.py) |
| How does the app track progress and apply a recipient list to one run? | [Workflow adapter](Workflow/run_delta_workflow.py) and [run reporting](Workflow/run_reporting.py) |
| How are files matched, verified and classified? | [Import engine](Workflow/Automation/main.py), starting with `process_delta_file` |
| What happens with a corrupt ZIP, a late report or a timeout? | [Import regression tests](tests/test_import.py) and [workflow checks](Workflow/check_setup.py) |

[More projects by Can Kuvelet](https://kuvelet.github.io/portfolio/)
