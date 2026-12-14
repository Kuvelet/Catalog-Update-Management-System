using System.Text.RegularExpressions;

namespace DeltaDailyLauncher;

sealed class RecipientDialog : Form
{
    private readonly TextBox addresses = new() { Dock = DockStyle.Fill, MaxLength = 2000 };
    internal string Recipients { get; private set; } = "";

    internal RecipientDialog(string defaults)
    {
        Text = "Email this run's report";
        StartPosition = FormStartPosition.CenterParent;
        ClientSize = new Size(660, 225);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = MinimizeBox = false;
        Font = new Font("Segoe UI", 10);
        BackColor = Color.White;
        AutoScaleMode = AutoScaleMode.Dpi;
        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(20), ColumnCount = 1, RowCount = 4 };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 38));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 38));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.Controls.Add(new Label { Text = "Who should receive the completion report?", AutoSize = true }, 0, 0);
        addresses.Text = defaults;
        layout.Controls.Add(addresses, 0, 1);
        layout.Controls.Add(new Label { Dock = DockStyle.Fill, Text = "Separate addresses with semicolons or commas. Applies only to this run." }, 0, 2);
        var buttons = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, FlowDirection = FlowDirection.RightToLeft };
        var start = new Button { Text = "Start Automation", AutoSize = true, Padding = new Padding(8, 4, 8, 4), BackColor = Color.FromArgb(0, 89, 156), ForeColor = Color.White, FlatStyle = FlatStyle.Flat };
        var cancel = new Button { Text = "Cancel", AutoSize = true, Padding = new Padding(8, 4, 8, 4), DialogResult = DialogResult.Cancel };
        start.Click += (_, _) => {
            try { Recipients = Normalize(addresses.Text); DialogResult = DialogResult.OK; }
            catch (ArgumentException error) { MessageBox.Show(this, error.Message, "Check recipients", MessageBoxButtons.OK, MessageBoxIcon.Information); }
        };
        buttons.Controls.AddRange([start, cancel]);
        layout.Controls.Add(buttons, 0, 3);
        Controls.Add(layout);
        AcceptButton = start;
        CancelButton = cancel;
    }

    internal static string Normalize(string value)
    {
        const string pattern = @"\A[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+\z";
        var parts = value.Split([';', ',']).Select(s => s.Trim()).ToArray();
        if (value.Length is < 1 or > 2000 || value.Contains('\r') || value.Contains('\n') || parts.Length > 50 || parts.Any(s => !Regex.IsMatch(s, pattern)))
            throw new ArgumentException("Enter valid email addresses separated by semicolons or commas (up to 50 addresses).");
        return string.Join(";", parts.Distinct(StringComparer.OrdinalIgnoreCase));
    }
}
