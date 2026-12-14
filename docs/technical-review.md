# Technical review

The desktop client and Windows Task Scheduler both request work from one Windows host. The host owns the browser session, Outlook profile and processing history. Each request gets its own folder, Python process and log. A user can close the client and reopen it to check the same run.

## Trace one request

| Question | Implementation | Decision |
| --- | --- | --- |
| How does an import start? | [Desktop launcher](../AppSource/Program.cs) and [scheduled submission](../Worker/submit_scheduled.py) | Write a request into a temporary folder, then rename the folder to a 32-character request ID. Only the finished name is eligible for pickup. |
| What can a request do? | [Request validation and locks](../Workflow/layout_support.py) | Check its size, fields, version, ID and fixed action. Accept recipients only for imports. |
| Who owns the work? | [Worker](../Worker/delta_worker.py) | Claim a request by moving it from `Queue` to `Runs`, start one child and wait for its exit. Separate local file locks guard the worker and the import. |
| How does the app follow progress? | [Workflow adapter](../Workflow/run_delta_workflow.py) and [run reporting](../Workflow/run_reporting.py) | Load the import module in the child, observe each file result, and publish timestamps, counts and reasons. Replace JSON status files atomically. |
| How can a reviewer inspect the output? | [Summary panel](../AppSource/RunSummaryPanel.cs), [archive lookup](../AppSource/ResultViewer.cs) and [log reader](../AppSource/LiveLogPanel.cs) | Show current and previous runs, tail the UTF-8 log incrementally and select the matching archive in Windows Explorer. An ambiguous match leaves the report unavailable. |

The scheduled entry point checks the worker heartbeat and tries to start the worker if needed. A successful task exit confirms submission to the queue. The run status and email carry the import outcome. A scheduled request can wait behind an active run even when the desktop button is disabled.

The worker publishes its heartbeat about every two seconds while waiting for the child. On restart it waits for a surviving automation lock and marks unfinished requests as interrupted. Automatically replaying one could submit an import that PIM had already accepted. The optional [console viewer](../Worker/show_progress.py) follows the same log in a separate process.

## How the importer decides a file is finished

Follow `process_delta_file` in [the import module](../Workflow/Automation/main.py).

1. **Choose a version.** Compare the last modification timestamp, in nanoseconds, with the recorded value for the source path. An unchanged timestamp skips copying, browser submission and result lookup. This assumes the source publisher updates the timestamp when content changes.
2. **Establish the comparison file.** Copy to the staging folder, compare source and copy sizes, then compute the SHA-256 digest of the staged copy. The digest compares the staged bytes to the input inside the returned ZIP. The original source and staged copy receive a size check only.
3. **Confirm submission.** Playwright runs the import in Chromium and waits up to ten seconds for the submission message. There are three total browser attempts, separated by ten seconds. A lost confirmation can lead to a duplicate submission. A screenshot error after confirmation is logged without repeating the submission.
4. **Identify a candidate.** Consider ZIPs matching the naming marker and created or modified since two seconds before the browser attempt. The time tolerance accommodates small timing differences. The integration has no PIM job ID, so timing and file contents provide the correlation.
5. **Verify the archive.** Require two matching observations of its size and modification time. Check the input member by name, uncompressed size and digest, then run the ZIP cyclic redundancy check across all members. The corresponding `.error` member must be readable from that same archive. A valid archive can appear before the report. If its size or timestamp changes, the stability check starts over.
6. **Classify and persist.** Decode the report, including byte-order-marked UTF-16, and count records with Python's CSV reader. The format defines one record as clean. Zero or multiple records indicate processing errors. Both completed outcomes advance the saved timestamp. A processing error allows the next file to start.

The verification deadline is twelve hours **per submitted file**, measured with a monotonic clock from confirmation. The initial fifteen-second wait counts toward that deadline. Subsequent polling sleeps for up to ten seconds between passes, plus the time spent reading the folder and checking archives. A timeout stops the sequence. Previously completed files retain their state. The owner alert can include the latest matching archive even if its required error report never arrived.

The adapter publishes a completed file's ZIP as soon as it can. It copies to a temporary name, compares size and SHA-256 with the verified archive and replaces the destination. A failed copy gets another attempt at the end of a completed run. The app can therefore report an incomplete set of copies separately from PIM processing errors.

## Recovery and access boundaries

* The [reset handler](../Workflow/reset_processing_state.py) takes the import lock, checks the waiting queue and rejects requests older than 30 seconds. It backs up an existing record and replaces it with an empty state object. Keeping a valid state file prevents fallback to the legacy state. Resetting starts no import.
* The [recipient dialog](../AppSource/RecipientDialog.cs) and [server-side validator](../Workflow/email_recipients.py) validate address format. The child applies a manual selection in memory for that run. The separate automation failure address remains unchanged. Errors caught inside the importer's main workflow trigger an owner email attempt. A failure before that workflow starts, or an Outlook outage, may leave only status and log evidence.
* This is a single-host design with a trusted shared folder. Requester names are display labels. File permissions govern who may submit work, see selected recipients, read logs, access reports and request a state reset. The local locks do not coordinate independent worker hosts.

## Public source and deployment boundaries

The repository retains the Windows Forms client, worker, scheduled entry point, adapter, import engine, reporting and test logic. Public names replace the private file identifiers, ZIP marker, report menu labels, application paths and host. Branding was removed and the summary panel was given 32 extra pixels for longer error details. The public readiness check validates the source tree in place of the private deployment manifest.

The private installation also requires an authorized PIM test environment, a signed-in Windows session, a matching browser installation, classic Outlook with a configured profile and signature, and access to the input, staging, results and application folders. Host-specific installers, scheduler exports, login material, run data and binary builds are excluded.

| Integration boundary | Private values needed |
| --- | --- |
| Worker | [Settings structure](../Config/settings.example.json) for the shared root, worker computer, Python executable, automation directory, local lock directory and console preference. The worker reads a separate ignored `Config/settings.json`. |
| Client | `CATALOG_SHARED_ROOT` and `CATALOG_WORKER_HOST` must match the worker deployment. |
| Import | `CATALOG_INCOMING`, `CATALOG_STAGING`, `CATALOG_RESULTS`, `CATALOG_LOGIN_URL`, `CATALOG_USERNAME` and `CATALOG_PASSWORD`. Supply secrets through the private host environment. |
| Mail | `CATALOG_REPORT_RECIPIENTS`, `CATALOG_OWNER` and `CATALOG_SIGNATURE`. |

The public version reads deployment values from the environment instead of storing them in source. The worker can still read a literal completion list from the original configuration format. Reconstruction requires matching the target system's selectors, filenames, ZIP naming and report conventions. The [Python dependency list](../requirements.txt) records the direct integration dependencies. The Windows client targets .NET 8.

## Isolated verification

| Check | What it exercises |
| --- | --- |
| `python -B -m unittest discover -s tests -v` | [Five public regression tests](../tests/test_import.py) run the actual archive, state and classification code in temporary directories. They exercise same-size mismatches, split archives, a corrupted report, late report arrival, repeat runs and timeout behavior. The clock, browser and mail boundaries are isolated. |
| `python -B Workflow/check_setup.py --self-test` | [Windows integration checks](../Workflow/check_setup.py) use a temporary queue and test fixture in place of PIM. They cover process locking, partial report publication, per-file status, interruption, routing, reset safeguards and scheduled submission. |
| [Build script](../Build_App.ps1) and the launcher's `--self-test-report <output-file>` mode | Build the Windows client and verify request serialization, saved summaries, elapsed time, incremental log reading, tab order and archive selection against temporary files. |

These checks run without a production queue, live imports or outgoing email. They cannot confirm a particular PIM installation's current selectors, account access or mail delivery.
