using System.Text.Json;
using System.Text.RegularExpressions;
namespace DeltaDailyLauncher;

sealed record FileResult(string Name, string Status, string Detail);
sealed record RunSummaryData(string Id, string Status, DateTimeOffset? Started, DateTimeOffset? Finished,
    DateTimeOffset? Updated, double? Elapsed, FileResult[] Files);

sealed class RunSummaryPanel : UserControl
{
    private readonly Label heading = new() { AutoSize = true, Font = new Font("Segoe UI", 12, FontStyle.Bold), ForeColor = Color.FromArgb(0, 82, 145) };
    private readonly Label timing = new() { Dock = DockStyle.Fill, AutoSize = true };
    private readonly Label counts = new() { Dock = DockStyle.Fill, AutoSize = true };
    private readonly TableLayoutPanel files = new() { Dock = DockStyle.Fill, ColumnCount = 3, RowCount = 1 };
    internal string SharedRoot { get; set; } = LauncherForm.Root;
    internal event Action<string>? ElapsedChanged;
    internal bool ShowHistoryButton { set => history.Visible = value; }
    private readonly Button history = new() { Text = "Previous runs", Size = new Size(110, 30), Anchor = AnchorStyles.Right, Margin = Padding.Empty };
    private readonly ToolTip detailsTip = new();
    private readonly System.Windows.Forms.Timer clock = new() { Interval = 1000 };
    private RunSummaryData? data;
    private bool online;
    private bool checkingReports;
    private DateTime nextReportCheck;
    private readonly List<(Button Button, string Name)> reportButtons = new();

    internal RunSummaryPanel()
    {
        Dock = DockStyle.Fill;
        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 4, Padding = new Padding(8), BackColor = Color.FromArgb(247, 249, 251) };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 36));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 26));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 26));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        for (int i = 0; i < 3; i++) files.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 33.333f));
        files.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        var titleRow = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, Margin = Padding.Empty };
        titleRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        titleRow.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 120));
        titleRow.Controls.Add(heading, 0, 0);
        titleRow.Controls.Add(history, 1, 0);
        history.Click += async (_, _) => await ResultViewer.ShowHistory(this, SharedRoot);
        layout.Controls.Add(titleRow, 0, 0); layout.Controls.Add(timing, 0, 1);
        layout.Controls.Add(counts, 0, 2); layout.Controls.Add(files, 0, 3);
        Controls.Add(layout);
        clock.Tick += (_, _) => { UpdateTime(); _ = CheckReports(); };
        clock.Start(); ShowRun(null, false);
    }

    internal static RunSummaryData? Read(string control, string? id)
    {
        if (id is null || !Regex.IsMatch(id, @"\A[0-9a-f]{32}\z")) return null;
        string path = Path.Combine(control, "Runs", id, "status.json");
        if (!File.Exists(path)) return null;
        using var stream = SharedFiles.OpenRead(path);
        if (stream.Length > 65536) throw new IOException("Run summary is too large.");
        using var document = JsonDocument.Parse(stream);
        var root = document.RootElement;
        static string Text(JsonElement r, string key) => r.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : "";
        static DateTimeOffset? Date(JsonElement r, string key) => DateTimeOffset.TryParse(Text(r, key), out var v) ? v : null;
        if (Text(root, "request_id") != id) throw new IOException("Run summary does not match its request.");
        var rows = root.TryGetProperty("files", out var values) && values.ValueKind == JsonValueKind.Array
            ? values.EnumerateArray().Select(r => new FileResult(Text(r, "file_name"), Text(r, "status"), Text(r, "detail"))).ToArray() : [];
        double? elapsed = root.TryGetProperty("elapsed_seconds", out var seconds) && seconds.ValueKind == JsonValueKind.Number && seconds.TryGetDouble(out double number) ? number : null;
        return new(id, Text(root, "status"), Date(root, "started_utc"), Date(root, "finished_utc"), Date(root, "updated_utc"), elapsed, rows);
    }

    internal static string Duration(RunSummaryData run, DateTimeOffset current, bool connected)
    {
        if (run.Started is null) return "Unavailable";
        bool active = run.Status is "Processing" or "Finishing";
        double seconds = !active && run.Elapsed is not null ? run.Elapsed.Value :
            ((run.Finished ?? (active && connected ? current : run.Updated ?? run.Started.Value)) - run.Started.Value).TotalSeconds;
        long total = (long)Math.Max(0, seconds);
        return $"{total / 3600:00}:{total / 60 % 60:00}:{total % 60:00}";
    }

    internal void ShowRun(RunSummaryData? value, bool connected)
    {
        data = value; online = connected;
        heading.Text = value is null ? "Last Run" : ((value.Status is "Processing" or "Finishing") && connected ? "Current Run" : "Last Run") + "  |  " + value.Status;
        counts.Text = value is null ? "No automation run is available yet." :
            $"{value.Files.Count(f => f.Status.StartsWith("PROCESSED"))} processed   |   {value.Files.Count(f => f.Status == "SKIPPED")} skipped   |   {value.Files.Count(f => f.Status == "PROCESSED WITH ERRORS")} with processing errors   |   {value.Files.Count(f => f.Status == "FAILED")} failed";
        if (value is not null && value.Files.Length == 0) counts.Text = "Per-file results were not saved for this run.";
        string key = value is null ? "" : System.Text.Json.JsonSerializer.Serialize(new { value.Id, value.Status, value.Files });
        if (!Equals(files.Tag, key))
        {
            files.Tag = key;
            reportButtons.Clear();
            nextReportCheck = DateTime.MinValue;
            while (files.Controls.Count > 0) files.Controls[0].Dispose();
            int row = 0;
            foreach (var f in value?.Files ?? [])
            {
                string label = f.Status switch { "PROCESSED WITHOUT ERRORS" => "Processed without errors", "PROCESSED WITH ERRORS" => "Processed with errors", "SKIPPED" => "Skipped, source unchanged", "FAILED" => "Failed", "NOT RUN" => "Not run", _ => f.Status };
                bool problem = f.Status is "FAILED" or "PROCESSED WITH ERRORS" or "Interrupted";
                if (problem && !string.IsNullOrWhiteSpace(f.Detail)) label += "\r\n" + f.Detail;
                var card = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 3, BackColor = Color.White, Padding = new Padding(10, 5, 10, 5), Margin = new Padding(4, 5, 4, 3) };
                card.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
                card.RowStyles.Add(new RowStyle(SizeType.Absolute, 24));
                card.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
                card.RowStyles.Add(new RowStyle(SizeType.Absolute, 30));
                card.Controls.Add(new Label { Text = f.Name, Dock = DockStyle.Fill, Font = new Font("Segoe UI", 10, FontStyle.Bold) }, 0, 0);
                var resultLabel = new Label { Text = label, Dock = DockStyle.Fill, AutoEllipsis = true, ForeColor = problem ? Color.Firebrick : Color.FromArgb(55, 65, 75) };
                detailsTip.SetToolTip(resultLabel, label);
                card.Controls.Add(resultLabel, 0, 1);
                bool processed = f.Status.StartsWith("PROCESSED");
                string buttonText = processed ? "Report pending" : f.Status switch
                { "Processing" => "Processing", "Waiting" => "Waiting", "SKIPPED" => "Skipped", "NOT RUN" => "Not run", _ => "Unavailable" };
                var view = new Button { Text = buttonText, Size = new Size(110, 30), Anchor = AnchorStyles.Left, Margin = Padding.Empty, Enabled = false };
                if (processed) reportButtons.Add((view, f.Name));
                string runId = value!.Id;
                view.Click += async (_, _) => await ResultViewer.ShowFiles(this, SharedRoot, runId, f.Name);
                card.Controls.Add(view, 0, 2);
                files.Controls.Add(card, row++, 0);
            }
        }
        UpdateTime();
        _ = CheckReports();
    }

    private async Task CheckReports()
    {
        if (checkingReports || IsDisposed || data is null
            || !Regex.IsMatch(data.Id, @"\A[0-9a-f]{32}\z") || DateTime.UtcNow < nextReportCheck || reportButtons.Count == 0) return;
        checkingReports = true;
        string id = data.Id;
        var targets = reportButtons.ToArray();
        try
        {
            var ready = await Task.Run(() => targets.Select(item => ResultViewer.ArchiveAvailable(SharedRoot, id, item.Name)).ToArray());
            if (IsDisposed || data?.Id != id) return;
            for (int i = 0; i < targets.Length; i++)
            {
                var button = targets[i].Button;
                if (button.IsDisposed) continue;
                button.Text = ready[i] ? "View files" : "Report pending";
                button.Enabled = ready[i];
            }
        }
        finally { checkingReports = false; nextReportCheck = DateTime.UtcNow.AddSeconds(5); }
    }

    internal void ConnectionLost() { online = false; UpdateTime(); }

    private void UpdateTime()
    {
        if (data is null) { ElapsedChanged?.Invoke(""); timing.Text = "Started: —     Completed: —     Elapsed: —"; return; }
        string start = data.Started?.ToLocalTime().ToString("MMM dd, yyyy  h:mm:ss tt") ?? "Unavailable";
        string end = data.Finished?.ToLocalTime().ToString("MMM dd, yyyy  h:mm:ss tt") ?? ((data.Status is "Processing" or "Finishing") && online ? "In progress" : "Not confirmed");
        ElapsedChanged?.Invoke("Elapsed: " + Duration(data, DateTimeOffset.UtcNow, online));
        timing.Text = $"Started: {start}     Completed: {end}     Elapsed: {Duration(data, DateTimeOffset.UtcNow, online)}";
    }

    protected override void Dispose(bool disposing) { if (disposing) { clock.Dispose(); detailsTip.Dispose(); } base.Dispose(disposing); }
}
