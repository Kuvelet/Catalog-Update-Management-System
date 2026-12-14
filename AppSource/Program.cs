using System.Diagnostics;
using System.Text;
using System.Text.Json;

namespace DeltaDailyLauncher;

static class Program
{
    [STAThread]
    static void Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        if (args.Length == 2 && args[0] == "--recipients-preview")
        {
            using var dialog = new RecipientDialog("person1@example.com;person2@example.com") { ShowInTaskbar = false, Opacity = 0 };
            dialog.Show();
            Application.DoEvents();
            using var bitmap = new Bitmap(dialog.Width, dialog.Height);
            dialog.DrawToBitmap(bitmap, new Rectangle(Point.Empty, dialog.Size));
            bitmap.Save(args[1], System.Drawing.Imaging.ImageFormat.Png);
            return;
        }
        if (args.Length == 2 && args[0] == "--self-test-report")
        {
            SelfTest(args[1]);
            return;
        }
        if (args.Length == 2 && (args[0] == "--offline-preview" || args[0] == "--help-preview"))
        {
            // Packaging smoke test only: no timers, share reads, requests, or database access.
            using var form = new LauncherForm(true) { ShowInTaskbar = false, Opacity = 0 };
            form.LoadPreview();
            if (args[0] == "--help-preview") form.ShowHelp();
            form.Show();
            Application.DoEvents();
            using var bitmap = new Bitmap(form.Width, form.Height);
            form.DrawToBitmap(bitmap, new Rectangle(Point.Empty, form.Size));
            bitmap.Save(args[1], System.Drawing.Imaging.ImageFormat.Png);
            form.Close();
            return;
        }
        if (!Path.IsPathFullyQualified(LauncherForm.Root) || string.IsNullOrWhiteSpace(LauncherForm.WorkerHost))
        {
            MessageBox.Show("A private shared folder and worker host are required for this deployment.", "Delta Daily Import");
            return;
        }
        Application.Run(new LauncherForm());
    }

    private static void SelfTest(string report)
    {
        string root = Path.Combine(Path.GetTempPath(), "DeltaDailyAppTest_" + Guid.NewGuid().ToString("N"));
        string control = Path.Combine(root, "Control");
        try
        {
            Directory.CreateDirectory(Path.Combine(control, "Queue"));
            Directory.CreateDirectory(Path.Combine(control, "Runs"));
            File.WriteAllText(Path.Combine(control, "worker.json"), JsonSerializer.Serialize(new {
                updated_utc = DateTimeOffset.UtcNow, layout = "compact-v1", state = "Online", computer = LauncherForm.WorkerHost }));
            string id = Guid.NewGuid().ToString("N");
            bool remembered = false;
            LauncherForm.PublishRequest(control, id, () => remembered = true);
            using var request = JsonDocument.Parse(File.ReadAllText(Path.Combine(control, "Queue", id, "request.json")));
            if (!remembered || request.RootElement.GetProperty("action").GetString() != "run_automation") throw new Exception("Publish failed");
            if (LauncherForm.ReadSnapshotFrom(control, id).State != "Queued") throw new Exception("Queue state failed");
            string run = Path.Combine(control, "Runs", id);
            Directory.Move(Path.Combine(control, "Queue", id), run);
            foreach (string state in new[] { "Processing", "Completed", "Completed with errors", "State reset", "Failed", "Interrupted" })
            {
                File.WriteAllText(Path.Combine(run, "status.json"), JsonSerializer.Serialize(new { request_id = id, status = state, message = "Simulated" }));
                if (LauncherForm.ReadSnapshotFrom(control, id).State != state) throw new Exception("State failed: " + state);
            }
            var reader = new LiveLogReader();
            string log = Path.Combine(run, "workflow.log");
            File.WriteAllText(log, "First line\n", new UTF8Encoding(false));
            if (!reader.Read(control, id).Text.Contains("First line")) throw new Exception("Initial log failed");
            File.AppendAllText(log, "Second line\n", new UTF8Encoding(false));
            if (reader.Read(control, id).Text != "Second line\n") throw new Exception("Incremental log failed");
            string resetId = Guid.NewGuid().ToString("N");
            LauncherForm.PublishRequest(control, resetId, () => { }, "reset_processing_state");
            using var reset = JsonDocument.Parse(File.ReadAllText(Path.Combine(control, "Queue", resetId, "request.json")));
            if (reset.RootElement.GetProperty("action").GetString() != "reset_processing_state") throw new Exception("Reset request action failed");
            if (reset.RootElement.TryGetProperty("report_recipients", out _)) throw new Exception("Reset has unexpected recipients");
            string emailId = Guid.NewGuid().ToString("N");
            LauncherForm.PublishRequest(control, emailId, () => { }, "run_automation", "one@example.com, two@example.com;one@example.com");
            using var email = JsonDocument.Parse(File.ReadAllText(Path.Combine(control, "Queue", emailId, "request.json")));
            if (email.RootElement.GetProperty("report_recipients").GetString() != "one@example.com;two@example.com") throw new Exception("Recipients not saved correctly");
            if (request.RootElement.TryGetProperty("report_recipients", out _)) throw new Exception("Default request has an override");
            foreach (string invalid in new[] { "", "invalid", "one@example.com;", "one@example.com\r\nBcc:bad@example.com" })
            {
                try { RecipientDialog.Normalize(invalid); throw new Exception("Invalid recipients accepted"); }
                catch (ArgumentException) { }
            }
            var started = DateTimeOffset.Parse("2026-10-15T23:00:00Z");
            var active = new RunSummaryData(id, "Processing", started, null, started.AddMinutes(2), null,
                [new("Flip.flip", "Processing", "")]);
            if (RunSummaryPanel.Duration(active, started.AddHours(25).AddSeconds(7), true) != "25:00:07") throw new Exception("Live elapsed calculation failed");
            if (RunSummaryPanel.Duration(active, started.AddHours(25), false) != "00:02:00") throw new Exception("Offline elapsed calculation failed");
            var finished = active with { Status = "Failed", Finished = started.AddMinutes(12), Elapsed = 720 };
            if (RunSummaryPanel.Duration(finished, started.AddDays(2), true) != "00:12:00") throw new Exception("Final elapsed did not freeze");
            File.WriteAllText(Path.Combine(run, "status.json"), JsonSerializer.Serialize(new { request_id = id, status = "Failed", started_utc = started,
                finished_utc = started.AddMinutes(12), elapsed_seconds = 720, files = new[] { new { file_name = "Flip.flip", status = "FAILED", detail = "Required report missing." } } }));
            var restored = RunSummaryPanel.Read(control, id);
            if (restored?.Files[0].Name != "Flip.flip" || restored.Files[0].Detail != "Required report missing." || restored.Started != started) throw new Exception("Saved run restoration failed");
            ResultViewer.SelfTest(root);
            using (var preview = new LauncherForm(true)) preview.VerifyLayout();
            File.WriteAllText(report, "PASS: request handling, states, live log, elapsed timer, saved summary, layout order, same-run report archive selection, missing reports and invalid IDs. No production request submitted.");
        }
        catch (Exception error) { File.WriteAllText(report, "FAIL: " + error); Environment.ExitCode = 1; }
        finally { if (Directory.Exists(root)) Directory.Delete(root, true); }
    }
}

sealed record Snapshot(bool Online, string WorkerText, string State, string Message, string? ReportsFolder = null, string? RequestId = null, bool Busy = false, RunSummaryData? Summary = null);

sealed class WorkerStatusDot : Control
{
    public WorkerStatusDot()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer, true);
        ForeColor = Color.Gray;
        TabStop = false;
        AccessibleName = "Worker status: checking";
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        base.OnPaint(e);
        e.Graphics.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        float diameter = Math.Min(ClientSize.Width, ClientSize.Height) - 2;
        if (diameter <= 0) return;
        using var brush = new SolidBrush(ForeColor);
        e.Graphics.FillEllipse(brush, (ClientSize.Width - diameter) / 2, (ClientSize.Height - diameter) / 2, diameter, diameter);
    }
}

sealed class LauncherForm : Form
{
    internal static readonly string Root = Environment.GetEnvironmentVariable("CATALOG_SHARED_ROOT") ?? "";
    internal static readonly string WorkerHost = Environment.GetEnvironmentVariable("CATALOG_WORKER_HOST") ?? "";
    private static readonly string ControlRoot = Path.Combine(Root, "Control");
    private static readonly string LocalFolder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "CatalogImportLauncher");
    private static readonly string LastRequestFile = Path.Combine(LocalFolder, "last-request.txt");
    private readonly Label worker = new() { Text = "Checking worker...", AutoSize = true, ForeColor = Color.DimGray };
    private readonly WorkerStatusDot workerDot = new() { Size = new Size(12, 12), Anchor = AnchorStyles.Left, Margin = new Padding(0, 0, 7, 0) };
    private readonly Label state = new() { Text = "Ready", AutoSize = true, Font = new Font("Segoe UI", 12, FontStyle.Bold) };
    private readonly Label elapsed = new() { AutoSize = true, Anchor = AnchorStyles.Right, ForeColor = Color.DimGray };
    private readonly Label message = new() { Text = "", Dock = DockStyle.Fill, AutoEllipsis = true };
    private readonly Label requestLabel = new() { Text = "", AutoSize = true, ForeColor = Color.DimGray };
    private readonly ProgressBar progress = new() { Dock = DockStyle.Fill, Height = 12, Style = ProgressBarStyle.Blocks };
    private readonly Button generate = new() { Text = "Run Automation", UseMnemonic = false, AutoSize = true, Padding = new Padding(12, 6, 12, 6), Enabled = false };
    private readonly Button reports = new() { Text = "Open Reports Folder", AutoSize = true, Padding = new Padding(12, 6, 12, 6) };
    private readonly System.Windows.Forms.Timer timer = new() { Interval = 2000 };
    private readonly LiveLogPanel liveLog = new();
    private readonly RunSummaryPanel runSummary = new();
    private readonly TabControl tabs = new() { Dock = DockStyle.Fill };
    private readonly Button resetState = new() { Text = "Reset Processing State", AutoSize = true, Padding = new Padding(12, 6, 12, 6), Enabled = false };
    internal void ShowHelp() => tabs.SelectedIndex = 0;
    internal void VerifyLayout()
    {
        if (tabs.SelectedIndex != 0 || tabs.TabPages[0].Text != "Automation Overview" || tabs.TabPages[1].Text != "Live Log") throw new Exception("Tab ordering failed");
        if (runSummary.Parent != tabs.Parent) throw new Exception("Run summary must stay above the tabs");
        if (generate.Parent?.Controls[1] != resetState || generate.Parent.Controls[2] != reports) throw new Exception("Button ordering failed");
    }
    private string? requestId;
    private bool refreshing;
    private bool submitting;
    private bool online;
    private string currentState = "Ready";

    private string? completedReportsFolder;

    public LauncherForm() : this(false) { }

    internal void LoadPreview()
    {
        worker.Text = "Import worker: online (design preview)";
        workerDot.ForeColor = Color.FromArgb(0, 220, 90);
        state.Text = "Completed with errors";
        var start = new DateTimeOffset(2026, 10, 15, 19, 0, 0, TimeSpan.FromHours(-4));
        runSummary.ShowRun(new RunSummaryData("preview", "Completed with errors", start, start.AddMinutes(18).AddSeconds(42), start.AddMinutes(18).AddSeconds(42), 1122,
            [new("Flip.flip", "PROCESSED WITHOUT ERRORS", ""), new("PartAdd.part", "PROCESSED WITH ERRORS", ""), new("Interchange.interchange", "PROCESSED WITHOUT ERRORS", "")]), true);
        tabs.SelectedIndex = 1;
        generate.Enabled = true;
        resetState.Enabled = true;
        liveLog.ApplyChunk(new LogChunk("DESIGN PREVIEW: simulated output only\r\n\r\n19:00:01 | INFO | Delta daily import started.\r\n19:00:02 | INFO | Flip.flip: checking source modification time.\r\n19:00:03 | INFO | Copied file verified.\r\n19:00:22 | INFO | 'Starting Report Call' appeared.\r\n19:00:37 | INFO | Waiting for the verified result ZIP and error report.\r\n", true, false, false));
    }

    internal LauncherForm(bool previewOnly)
    {
        Text = "Delta Daily Import";
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(1080, 860);
        MinimumSize = new Size(1020, 800);
        AutoScaleMode = AutoScaleMode.Dpi;
        Font = new Font("Segoe UI", 10);
        BackColor = Color.White;
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath) ?? SystemIcons.Application;

        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(24, 10, 24, 24), ColumnCount = 1, RowCount = 10 };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 60));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 28));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 250));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 0));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 0));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 18));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 50));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        var header = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 1 };
        header.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        header.Controls.Add(new Label { Text = "Delta Daily Import", AutoSize = true, Anchor = AnchorStyles.Left, Font = new Font("Segoe UI", 19, FontStyle.Bold), ForeColor = Color.FromArgb(0, 82, 145) }, 0, 0);
        layout.Controls.Add(header, 0, 0);
        var workerStatus = new TableLayoutPanel { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Anchor = AnchorStyles.Top | AnchorStyles.Left, ColumnCount = 2, RowCount = 1, Margin = new Padding(3, 0, 3, 0) };
        workerStatus.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        workerStatus.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        workerStatus.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        worker.Margin = Padding.Empty;
        worker.Anchor = AnchorStyles.Left;
        workerStatus.Controls.Add(workerDot, 0, 0);
        workerStatus.Controls.Add(worker, 1, 0);
        layout.Controls.Add(workerStatus, 0, 1);
        var statusStrip = new TableLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, ColumnCount = 2 };
        statusStrip.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        statusStrip.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        statusStrip.Controls.Add(state, 0, 0); statusStrip.Controls.Add(elapsed, 1, 0);
        runSummary.ElapsedChanged += text => elapsed.Text = text;
        layout.Controls.Add(statusStrip, 0, 3);
        layout.Controls.Add(message, 0, 4);
        var logTab = new TabPage("Live Log") { BackColor = Color.White };
        layout.Controls.Add(runSummary, 0, 2);
        logTab.Controls.Add(liveLog);
        var helpTab = new TabPage("Automation Overview") { BackColor = Color.White, Padding = new Padding(12) };
        helpTab.Controls.Add(new TextBox { Dock = DockStyle.Fill, Multiline = true, ReadOnly = true,
            ScrollBars = ScrollBars.Vertical, BorderStyle = BorderStyle.None, BackColor = Color.White,
            Font = new Font("Segoe UI", 10), Text = HelpContent.Text.Replace("\n", "\r\n") });
        tabs.TabPages.AddRange([helpTab, logTab]);
        tabs.SelectedIndex = 0;
        layout.Controls.Add(tabs, 0, 5);
        layout.Controls.Add(progress, 0, 6);
        layout.Controls.Add(requestLabel, 0, 7);
        layout.Controls.Add(new Label { Dock = DockStyle.Fill, Text = "PIM may take time to generate the reports. The selected recipients will be emailed when processing is complete. You can close this app after submitting your run.", ForeColor = Color.DimGray, Padding = new Padding(0, 8, 0, 0) }, 0, 8);
        var commands = new FlowLayoutPanel { AutoSize = true, Dock = DockStyle.Fill, WrapContents = true, Margin = new Padding(0, 12, 0, 0) };
        commands.Controls.AddRange([generate, resetState, reports]);
        layout.Controls.Add(commands, 0, 9);
        Controls.Add(layout);
        generate.BackColor = Color.FromArgb(0, 89, 156);
        generate.ForeColor = Color.White;
        generate.FlatStyle = FlatStyle.Flat;
        generate.FlatAppearance.BorderSize = 0;

        try
        {
            if (!previewOnly && File.Exists(LastRequestFile))
            {
                string value = File.ReadAllText(LastRequestFile).Trim();
                if (IsId(value)) requestId = value;
            }
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }

        generate.Click += async (_, _) => await Submit();
        resetState.Click += async (_, _) => await Submit("reset_processing_state");
        reports.Click += (_, _) => OpenFolder(completedReportsFolder ?? Path.Combine(Root, "Reports"));
        timer.Tick += async (_, _) => await RefreshStatus();
        if (!previewOnly)
            Shown += async (_, _) => { timer.Start(); await RefreshStatus(); };
        FormClosed += (_, _) => timer.Dispose();
    }

    private static bool IsId(string value) => value.Length == 32 && value.All(c => c is >= '0' and <= '9' or >= 'a' and <= 'f');

    private static string TextValue(JsonElement element, string key, string fallback = "") =>
        element.TryGetProperty(key, out var value) && value.ValueKind == JsonValueKind.String ? value.GetString() ?? fallback : fallback;

    private static JsonDocument ReadJson(string path)
    {
        using var stream = SharedFiles.OpenRead(path);
        if (stream.Length > 65536) throw new IOException("Status file is unexpectedly large.");
        var document = JsonDocument.Parse(stream);
        if (document.RootElement.ValueKind != JsonValueKind.Object)
        {
            document.Dispose();
            throw new JsonException("Status must be a JSON object.");
        }
        return document;
    }

    private static Snapshot ReadSnapshot(string? id)
    {
        bool busy = false;
        string? automationId = null;
        using (var heartbeat = ReadJson(Path.Combine(ControlRoot, "worker.json")))
        {
            automationId = TextValue(heartbeat.RootElement, "latest_automation_request");
            string active = TextValue(heartbeat.RootElement, "active_request");
            string latest = TextValue(heartbeat.RootElement, "latest_request");
            if (IsId(active)) id = active;
            else if (IsId(latest) && (id is null || !File.Exists(Path.Combine(ControlRoot, "Queue", id, "request.json")))) id = latest;
            busy = IsId(active) || (heartbeat.RootElement.TryGetProperty("busy", out var b) && b.ValueKind == JsonValueKind.True);
        }
        return ReadSnapshotFrom(ControlRoot, id) with { RequestId = id, Busy = busy, Summary = RunSummaryPanel.Read(ControlRoot, automationId) };
    }

    internal static Snapshot ReadSnapshotFrom(string controlRoot, string? id)
    {
        bool available = false;
        string workerText = "Import worker: offline or not responding";
        try
        {
            using var document = ReadJson(Path.Combine(controlRoot, "worker.json"));
            var root = document.RootElement;
            bool fresh = DateTimeOffset.TryParse(TextValue(root, "updated_utc"), out var updated)
                && DateTimeOffset.UtcNow - updated < TimeSpan.FromSeconds(25)
                && DateTimeOffset.UtcNow - updated > TimeSpan.FromSeconds(-60);
            available = fresh && TextValue(root, "layout") == "compact-v1" && TextValue(root, "state") == "Online" && TextValue(root, "computer").Equals(WorkerHost, StringComparison.OrdinalIgnoreCase);
            if (available) workerText = "Import worker: online";
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        catch (JsonException) { }
        if (id is null) return new Snapshot(available, workerText, "Ready", "");

        if (!IsId(id)) throw new IOException("Invalid request identifier.");
        string path = Path.Combine(controlRoot, "Runs", id, "status.json");
        if (File.Exists(path))
        {
            using var result = ReadJson(path);
            var root = result.RootElement;
            if (TextValue(root, "request_id") != id) throw new IOException("Request status does not match.");
            string status = TextValue(root, "status", "Unknown");
            string detail = TextValue(root, "message");
            if ((status is "Processing" or "Finishing") && !available)
                return new Snapshot(false, workerText, "Connection lost", "The worker is not responding. The run may still be active; do not submit it again yet.");
            string? folder = (status is "Completed" or "Completed with errors") ? SafeReportFolder(controlRoot, id, TextValue(root, "reports_folder")) : null;
            return new Snapshot(available, workerText, status, detail, folder);
        }
        if (File.Exists(Path.Combine(controlRoot, "Queue", id, "request.json")) || File.Exists(Path.Combine(controlRoot, "Runs", id, "request.json")))
            return new Snapshot(available, workerText, "Queued", available ? "Waiting for the worker." : "Waiting for the import worker to reconnect.");
        return new Snapshot(available, workerText, "Unknown", "No status was found for this request. Ask the workflow owner to check before retrying.");
    }

    private static string? SafeReportFolder(string controlRoot, string id, string folder)
    {
        if (string.IsNullOrWhiteSpace(folder)) return null;
        try
        {
            string expectedParent = Path.GetFullPath(Path.Combine(controlRoot, "..", "Reports"));
            string full = Path.GetFullPath(folder);
            return string.Equals(Path.GetDirectoryName(full), expectedParent, StringComparison.OrdinalIgnoreCase)
                && Path.GetFileName(full).EndsWith("_" + id, StringComparison.Ordinal) ? full : null;
        }
        catch (ArgumentException) { return null; }
        catch (NotSupportedException) { return null; }
    }

    private async Task RefreshStatus()
    {
        if (refreshing || submitting || IsDisposed) return;
        refreshing = true;
        try
        {
            string? requested = requestId;
            var snapshot = await Task.Run(() => ReadSnapshot(requested));
            if (IsDisposed || requested != requestId) return;
            requestId = snapshot.RequestId;
            online = snapshot.Online;
            runSummary.ShowRun(snapshot.Summary, snapshot.Online);
            currentState = snapshot.State;
            completedReportsFolder = snapshot.ReportsFolder;
            worker.Text = snapshot.WorkerText;
            workerDot.ForeColor = online ? Color.FromArgb(0, 220, 90) : Color.FromArgb(255, 45, 75);
            workerDot.AccessibleName = online ? "Worker status: online" : "Worker status: offline or not responding";
            workerDot.Invalidate();
            state.Text = snapshot.State;
            message.Text = snapshot.Message;
            requestLabel.Text = requestId is null ? "" : "Request: " + requestId;
            state.ForeColor = snapshot.State switch { "Completed" or "State reset" => Color.DarkGreen, "Completed with errors" => Color.DarkOrange, "Failed" or "Interrupted" => Color.Firebrick, _ => Color.Black };
            bool active = snapshot.State is "Processing" or "Finishing" or "Queued";
            var progressStyle = active ? ProgressBarStyle.Marquee : ProgressBarStyle.Blocks;
            if (progress.Style != progressStyle)
            {
                progress.Style = progressStyle;
                progress.MarqueeAnimationSpeed = active ? 30 : 0;
            }
            if (!active)
                progress.Value = (snapshot.State is "Completed" or "Completed with errors") ? 100 : 0;
            resetState.Enabled = online && !snapshot.Busy && (snapshot.State is "Ready" or "Completed" or "Completed with errors" or "State reset" or "Failed" or "Interrupted");
            generate.Enabled = online && !snapshot.Busy && (snapshot.State is "Ready" or "Completed" or "Completed with errors" or "State reset" or "Failed" or "Interrupted");
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException)
        {
            worker.Text = "Shared folder unavailable";
            runSummary.ConnectionLost();
            workerDot.ForeColor = Color.FromArgb(255, 45, 75);
            workerDot.AccessibleName = "Worker status: unavailable";
            workerDot.Invalidate();
            message.Text = error.Message;
            generate.Enabled = false;
            resetState.Enabled = false;
        }
        finally
        {
            try { if (!IsDisposed) await liveLog.RefreshLog(ControlRoot, requestId, currentState, message.Text); }
            finally { refreshing = false; }
        }
    }

    private async Task Submit(string action = "run_automation")
    {
        if (!online || submitting || refreshing) return;
        if (currentState == "Interrupted" && MessageBox.Show(this, "A previous run was interrupted. Has the workflow owner confirmed it is no longer running?", "Confirm before retrying", MessageBoxButtons.YesNo, MessageBoxIcon.Warning) != DialogResult.Yes) return;
        if (action == "reset_processing_state" && MessageBox.Show(this,
            "Reset the saved processing history?\n\nThe next manual or scheduled run will process all three files again, even if unchanged. No import will start now.",
            "Reset Processing State", MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;
        submitting = true;
        generate.Enabled = false;
        resetState.Enabled = false;
        string id = Guid.NewGuid().ToString("N");
        try
        {
            string? recipients = null;
            if (action == "run_automation")
            {
                string defaults = await Task.Run(() => {
                    using var document = ReadJson(Path.Combine(ControlRoot, "worker.json"));
                    return TextValue(document.RootElement, "default_report_recipients");
                });
                using var dialog = new RecipientDialog(defaults);
                if (dialog.ShowDialog(this) != DialogResult.OK) return;
                recipients = dialog.Recipients;
            }
            await Task.Run(() =>
            {
                var current = ReadSnapshot(null);
                if (!current.Online || current.Busy) throw new IOException("The worker is unavailable or already running. No request was sent.");
                PublishRequest(ControlRoot, id, () =>
                {
                    Directory.CreateDirectory(LocalFolder);
                    File.WriteAllText(LastRequestFile, id);
                    requestId = id;
                }, action, recipients);
            });
            tabs.SelectedIndex = 1;
            currentState = "Queued";
            state.Text = "Queued";
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException)
        {
            MessageBox.Show(this, "The request could not be confirmed. Check its status before trying again.\n\n" + error.Message, "Request problem", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        finally { submitting = false; await RefreshStatus(); }
    }

    internal static void PublishRequest(string control, string id, Action beforePublish, string action = "run_automation", string? recipients = null)
    {
        if (!IsId(id)) throw new IOException("Invalid request identifier.");
        if (action is not ("run_automation" or "reset_processing_state")) throw new IOException("Unsupported request action.");
        string queue = Path.Combine(control, "Queue");
        if (!Directory.Exists(queue)) throw new IOException("Queue unavailable. Ask the owner to start the worker.");
        string temporary = Path.Combine(queue, id + ".pending");
        string destination = Path.Combine(queue, id);
        if (Directory.Exists(temporary) || Directory.Exists(destination)) throw new IOException("Request already exists.");
        Directory.CreateDirectory(temporary);
        try
        {
            var payload = new Dictionary<string, object> { ["version"] = 1, ["request_id"] = id, ["action"] = action,
                ["requested_by"] = Environment.UserDomainName + " / " + Environment.UserName };
            if (recipients is not null)
            {
                if (action != "run_automation") throw new IOException("Recipients apply only to automation runs.");
                payload["report_recipients"] = RecipientDialog.Normalize(recipients);
            }
            string json = JsonSerializer.Serialize(payload);
            File.WriteAllText(Path.Combine(temporary, "request.json"), json, new UTF8Encoding(false));
            beforePublish();
            // Publish the complete folder at once; the worker ignores .pending folders.
            Directory.Move(temporary, destination);
        }
        catch
        {
            // Remove only our known unpublished files. A network error may leave a .pending folder.
            try
            {
                File.Delete(Path.Combine(temporary, "request.json"));
                if (Directory.Exists(temporary)) Directory.Delete(temporary);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            throw;
        }
    }

    private void OpenFolder(string path)
    {
        try
        {
            var start = new ProcessStartInfo("explorer.exe") { UseShellExecute = false };
            start.ArgumentList.Add(path);
            Process.Start(start);
        }
        catch (Exception error)
        {
            MessageBox.Show(this, error.Message, "Cannot open folder", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }
}
