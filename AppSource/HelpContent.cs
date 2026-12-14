namespace DeltaDailyLauncher;
static class HelpContent
{
    internal const string Text = """
Delta Daily Import: Step-by-Step Process

1. Start the automation
Click Run Automation and choose who should receive the completion report.
Windows Task Scheduler can also start a run. Scheduled runs use the usual recipients without asking.

2. Check the source files
The automation checks these files in order:
   1. Flip.flip
   2. PartAdd.part
   3. Interchange.interchange

The files come from the catalog team’s incoming folder.

3. Skip unchanged files
Each file's last-modified timestamp is compared with its previous processing record.
• Unchanged: skip the file.
• Changed or not previously processed: continue with the import.
Skipped files are not copied or imported and do not count as errors.

4. Copy the changed file
The file is copied to the import folder for the product information management (PIM) system.

The automation checks the copied file's size and records its checksum to verify the result later.

5. Start the PIM Test import
The automation signs into PIM Test and selects:
Tools → Administrator Reports → Import Catalog → Run
It waits for “Starting Report Call” to confirm submission.

6. Find and verify the result
The automation searches the results folder for the matching ZIP.

The ZIP must have stopped changing, pass integrity checks, and contain the exact imported file plus its corresponding error report:
• Flip.flip.error
• PartAdd.part.error
• Interchange.interchange.error

The automation waits up to 12 hours per imported file. If the required result is unavailable, it stops without starting the remaining imports.

7. Check the error report
• Exactly one row: processed without errors.
• Any other row count: processed with errors.
The result is recorded, then the automation continues to the next file. Files processed with errors are also considered processed for future skip checks.

8. Email the results and save reports
The completion email includes the results and verified ZIP attachments.
• SUCCESS: completed without processing errors, including when all files were skipped.
• FAILED: completed, but processing errors were found.
• AUTOMATION FAILED: the automation could not complete; only the automation owner receives this alert.

The Reports folder groups result ZIPs by run.

Each ZIP contains the imported file and its error report. No Excel reports are created. If all files are skipped, no new report folder is created.

Live Log
Use the Live Log tab to follow progress. Closing the app does not stop the automation.

Reset Processing State
This clears the saved skip history so the next manual or scheduled run processes all three files again.
It requires confirmation and does not start an import or delete logs or reports. It is available only while the automation is idle.
""";
}
