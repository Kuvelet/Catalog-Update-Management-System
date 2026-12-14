using System.IO.Compression;
using System.Text;
using System.Diagnostics;
using System.Text.RegularExpressions;

namespace DeltaDailyLauncher;

static class ResultViewer
{
    internal static string FindArchive(string root, string id, string name)
    {
        if (!Regex.IsMatch(id, @"\A[0-9a-f]{32}\z") || Path.GetFileName(name) != name || string.IsNullOrWhiteSpace(name))
            throw new IOException("Invalid report selection.");
        string reports = Path.Combine(root, "Reports");
        var matches = new List<string>();
        foreach (string folder in Directory.EnumerateDirectories(reports, "*_" + id))
        foreach (string path in Directory.EnumerateFiles(folder, "*.zip"))
        {
            using var stream = SharedFiles.OpenRead(path);
            using var zip = new ZipArchive(stream, ZipArchiveMode.Read);
            var source = zip.Entries.Where(e => e.Name.Equals(name, StringComparison.OrdinalIgnoreCase)).ToArray();
            if (source.Length == 0) continue;
            var errors = zip.Entries.Where(e => e.Name.Equals(name + ".error", StringComparison.OrdinalIgnoreCase)).ToArray();
            if (source.Length != 1 || errors.Length != 1) throw new IOException("The saved ZIP does not contain one unambiguous submitted file and error report.");
            matches.Add(path);
        }
        if (matches.Count != 1) throw new IOException(matches.Count == 0
            ? "No saved result ZIP is available for this file in this run. Reports appear as individual files finish processing. Skipped files do not produce new reports."
            : "More than one saved result matches this file. Please check the Reports folder.");
        return matches[0];
    }

    internal static bool ArchiveAvailable(string root, string id, string name)
    {
        try { FindArchive(root, id, name); return true; }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or InvalidDataException) { return false; }
    }

    internal static async Task ShowFiles(Control owner, string root, string id, string name)
    {
        try
        {
            owner.UseWaitCursor = true;
            string archive = await Task.Run(() => FindArchive(root, id, name));
            var start = new ProcessStartInfo("explorer.exe") { UseShellExecute = true };
            start.Arguments = "/select,\"" + archive + "\"";
            Process.Start(start);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidDataException or System.ComponentModel.Win32Exception)
        { MessageBox.Show(owner, "Could not open the saved report folder. " + error.Message, "Saved reports", MessageBoxButtons.OK, MessageBoxIcon.Information); }
        finally { owner.UseWaitCursor = false; }
    }

    internal static async Task ShowHistory(Control owner, string root)
    {
        try
        {
            owner.UseWaitCursor = true;
            var runs = await Task.Run(() => Directory.EnumerateDirectories(Path.Combine(root, "Control", "Runs"))
                .Select(path => { try { return RunSummaryPanel.Read(Path.Combine(root, "Control"), Path.GetFileName(path)); }
                    catch (Exception e) when (e is IOException or UnauthorizedAccessException or System.Text.Json.JsonException) { return null; } })
                .Where(r => r is not null && r.Started is not null && r.Files.Length > 0).Select(r => r!)
                .OrderByDescending(r => r.Started).ToArray());
            if (runs.Length == 0) { MessageBox.Show(owner, "No saved automation runs are available yet."); return; }
            using var dialog = new Form { Text = "Previous automation runs", StartPosition = FormStartPosition.CenterParent,
                Size = new Size(1040, 410), MinimumSize = new Size(980, 400), Font = new Font("Segoe UI", 10) };
            var layout = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(12), ColumnCount = 1, RowCount = 2 };
            layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 38)); layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            var select = new ComboBox { Dock = DockStyle.Fill, DropDownStyle = ComboBoxStyle.DropDownList };
            foreach (var run in runs) select.Items.Add($"{run.Started!.Value.ToLocalTime():MMM dd, yyyy  h:mm:ss tt}   |   {run.Status}");
            var summary = new RunSummaryPanel { SharedRoot = root, ShowHistoryButton = false };
            select.SelectedIndexChanged += (_, _) => summary.ShowRun(runs[select.SelectedIndex], false);
            select.SelectedIndex = 0;
            layout.Controls.Add(select, 0, 0); layout.Controls.Add(summary, 0, 1); dialog.Controls.Add(layout);
            owner.UseWaitCursor = false; dialog.ShowDialog(owner);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { MessageBox.Show(owner, "Saved runs are currently unavailable. Please check the shared folder connection."); }
        finally { owner.UseWaitCursor = false; }
    }

    internal static void SelfTest(string root)
    {
        string id = new string('a', 32), other = new string('b', 32);
        foreach (string run in new[] { id, other })
        {
            string folder = Path.Combine(root, "Reports", "test_" + run); Directory.CreateDirectory(folder);
            using var zip = ZipFile.Open(Path.Combine(folder, "result~Import.zip"), ZipArchiveMode.Create);
            using (var w = new StreamWriter(zip.CreateEntry("Flip.flip").Open())) w.Write(run == id ? "correct submission" : "wrong run");
            using (var w = new StreamWriter(zip.CreateEntry("Flip.flip.error").Open(), Encoding.Unicode)) w.Write("Column\r\nError details é");
        }
        if (!ArchiveAvailable(root, id, "Flip.flip") || ArchiveAvailable(root, id, "PartAdd.part")) throw new Exception("Report readiness detection failed");
        var result = FindArchive(root, id, "Flip.flip");
        if (result != Path.Combine(root, "Reports", "test_" + id, "result~Import.zip")) throw new Exception("Wrong run archive selected");
        try { FindArchive(root, id, "PartAdd.part"); throw new Exception("Missing report accepted"); } catch (IOException) { }
        try { FindArchive(root, "../bad", "Flip.flip"); throw new Exception("Invalid run accepted"); } catch (IOException) { }
    }
}
