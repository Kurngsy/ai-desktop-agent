using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Text;
using System.Windows.Forms;

namespace PrismBenchmark
{
    internal sealed class RoundResult
    {
        public int Round;
        public string Target;
        public string Chosen;
        public bool Correct;
        public long ElapsedMs;
    }

    internal sealed class LabForm : Form
    {
        private static readonly string[] Labels = {
            "Approve", "Archive", "Delegate", "Escalate", "Publish", "Reject",
            "Review", "Rollback", "Schedule", "Share", "Verify", "Withhold"
        };
        private static readonly string[] Priorities = { "Low", "Normal", "High" };

        private readonly string task;
        private readonly int seed;
        private readonly int rounds;
        private readonly string output;
        private readonly Random random;
        private readonly List<RoundResult> results = new List<RoundResult>();
        private readonly Stopwatch stopwatch = new Stopwatch();
        private readonly Timer advanceTimer = new Timer();
        private readonly Surface surface;
        private readonly DateTime startedAt = DateTime.UtcNow;
        private readonly string[] targetSequence;

        private string[] cells;
        private string targetLabel = "";
        private string targetToken = "";
        private string targetPriority = "";
        private string typed = "";
        private string selectedPriority = "";
        private string status = "";
        private bool statusGood;
        private bool accepting = true;
        private int roundIndex = -1;
        private int wrongClicks;

        public LabForm(string task, int seed, int rounds, string output)
        {
            this.task = task;
            this.seed = seed;
            this.rounds = rounds;
            this.output = Path.GetFullPath(output);
            random = new Random(seed);
            targetSequence = Shuffle((string[])Labels.Clone());
            Text = "Prism Benchmark Lab - " + task + " - " + seed;
            ClientSize = new Size(1000, 700);
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(15, 23, 42);
            surface = new Surface(this);
            surface.Dock = DockStyle.Fill;
            Controls.Add(surface);
            advanceTimer.Interval = 650;
            advanceTimer.Tick += delegate { Advance(); };
            Shown += delegate
            {
                Advance();
                surface.Focus();
            };
            FormClosed += delegate { advanceTimer.Stop(); };
        }

        public string TaskName { get { return task; } }
        public string[] Cells { get { return cells; } }
        public string[] PriorityNames { get { return Priorities; } }
        public string TargetLabel { get { return targetLabel; } }
        public string TargetToken { get { return targetToken; } }
        public string TargetPriority { get { return targetPriority; } }
        public string Typed { get { return typed; } }
        public string SelectedPriority { get { return selectedPriority; } }
        public int RoundIndex { get { return roundIndex; } }
        public int Rounds { get { return rounds; } }
        public int WrongClicks { get { return wrongClicks; } }
        public string StatusText { get { return status; } }
        public bool StatusGood { get { return statusGood; } }
        public bool IsAccepting { get { return accepting; } }

        private void Advance()
        {
            advanceTimer.Stop();
            roundIndex++;
            if (roundIndex >= rounds) { Finish(); return; }
            accepting = true;
            status = "";
            typed = "";
            selectedPriority = "";
            if (task == "choice")
            {
                targetLabel = targetSequence[roundIndex % targetSequence.Length];
                cells = Shuffle((string[])Labels.Clone());
            }
            else
            {
                string alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
                StringBuilder token = new StringBuilder();
                for (int i = 0; i < 6; i++)
                {
                    if (i == 3) token.Append('-');
                    token.Append(alphabet[random.Next(alphabet.Length)]);
                }
                targetToken = token.ToString();
                targetPriority = Priorities[random.Next(Priorities.Length)];
            }
            stopwatch.Restart();
            surface.Invalidate();
            surface.Focus();
        }

        private string[] Shuffle(string[] values)
        {
            for (int i = values.Length - 1; i > 0; i--)
            {
                int j = random.Next(i + 1);
                string temp = values[i]; values[i] = values[j]; values[j] = temp;
            }
            return values;
        }

        public void ClickChoice(int index)
        {
            if (!accepting || index < 0 || index >= cells.Length) return;
            string chosen = cells[index];
            bool correct = chosen == targetLabel;
            Record(targetLabel, chosen, correct);
        }

        public void SelectPriority(int index)
        {
            if (!accepting || index < 0 || index >= Priorities.Length) return;
            selectedPriority = Priorities[index];
            surface.Invalidate();
        }

        public void SubmitForm()
        {
            if (!accepting) return;
            string chosen = (selectedPriority.Length == 0 ? "(none)" : selectedPriority) + " / " + typed;
            bool correct = selectedPriority == targetPriority && typed == targetToken;
            Record(targetToken + " / " + targetPriority, chosen, correct);
        }

        public void AppendTyped(char value)
        {
            if (!accepting || value < 32 || value > 126 || typed.Length >= 32) return;
            typed += char.ToUpperInvariant(value);
            surface.Invalidate();
        }

        public void Backspace()
        {
            if (!accepting || typed.Length == 0) return;
            typed = typed.Substring(0, typed.Length - 1);
            surface.Invalidate();
        }

        private void Record(string target, string chosen, bool correct)
        {
            stopwatch.Stop();
            accepting = false;
            if (!correct) wrongClicks++;
            results.Add(new RoundResult
            {
                Round = roundIndex + 1,
                Target = target,
                Chosen = chosen,
                Correct = correct,
                ElapsedMs = stopwatch.ElapsedMilliseconds
            });
            statusGood = correct;
            status = correct ? "Correct" : "Incorrect";
            surface.Invalidate();
            advanceTimer.Start();
        }

        private void Finish()
        {
            int correct = results.Count(item => item.Correct);
            List<long> times = results.Select(item => item.ElapsedMs).OrderBy(value => value).ToList();
            long median = times.Count == 0 ? 0 : times[times.Count / 2];
            StringBuilder json = new StringBuilder();
            json.AppendLine("{");
            json.AppendLine("  \"schemaVersion\": 1,");
            json.AppendLine("  \"benchmark\": \"desktop-ai-operation\",");
            json.AppendLine("  \"task\": \"" + Escape(task) + "\",");
            json.AppendLine("  \"seed\": " + seed + ",");
            json.AppendLine("  \"rounds\": " + rounds + ",");
            json.AppendLine("  \"startedAt\": \"" + startedAt.ToString("o") + "\",");
            json.AppendLine("  \"completedAt\": \"" + DateTime.UtcNow.ToString("o") + "\",");
            json.AppendLine("  \"results\": [");
            for (int i = 0; i < results.Count; i++)
            {
                RoundResult item = results[i];
                json.Append("    {\"round\":").Append(item.Round)
                    .Append(",\"target\":\"").Append(Escape(item.Target))
                    .Append("\",\"chosen\":\"").Append(Escape(item.Chosen))
                    .Append("\",\"correct\":").Append(item.Correct ? "true" : "false")
                    .Append(",\"elapsedMs\":").Append(item.ElapsedMs).Append("}");
                json.AppendLine(i + 1 < results.Count ? "," : "");
            }
            json.AppendLine("  ],");
            json.AppendLine("  \"summary\": {");
            json.AppendLine("    \"correct\": " + correct + ",");
            json.AppendLine("    \"total\": " + results.Count + ",");
            json.AppendLine("    \"accuracy\": " + (results.Count == 0 ? 0 : (double)correct / results.Count).ToString("0.0000", System.Globalization.CultureInfo.InvariantCulture) + ",");
            json.AppendLine("    \"wrongClicks\": " + wrongClicks + ",");
            json.AppendLine("    \"medianElapsedMs\": " + median);
            json.AppendLine("  }");
            json.AppendLine("}");
            Directory.CreateDirectory(Path.GetDirectoryName(output));
            File.WriteAllText(output, json.ToString(), new UTF8Encoding(false));
            statusGood = correct == results.Count;
            status = "Complete: " + correct + "/" + results.Count;
            surface.Invalidate();
        }

        private static string Escape(string value)
        {
            return (value ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", "\\r").Replace("\n", "\\n");
        }

        private sealed class Surface : Control
        {
            private readonly LabForm form;
            public Surface(LabForm owner)
            {
                form = owner;
                DoubleBuffered = true;
                SetStyle(ControlStyles.Selectable, true);
                TabStop = true;
            }

            protected override void OnPaint(PaintEventArgs e)
            {
                base.OnPaint(e);
                Graphics g = e.Graphics;
                g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
                g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.ClearTypeGridFit;
                using (SolidBrush white = new SolidBrush(Color.FromArgb(241, 245, 249)))
                using (SolidBrush muted = new SolidBrush(Color.FromArgb(148, 163, 184)))
                using (SolidBrush accent = new SolidBrush(Color.FromArgb(56, 189, 248)))
                using (SolidBrush yellow = new SolidBrush(Color.FromArgb(250, 204, 21)))
                using (Font small = new Font("Segoe UI", 15, FontStyle.Regular))
                using (Font title = new Font("Segoe UI", 21, FontStyle.Bold))
                using (Font hero = new Font("Consolas", 30, FontStyle.Bold))
                using (Font button = new Font("Segoe UI", 19, FontStyle.Bold))
                {
                    g.Clear(Color.FromArgb(15, 23, 42));
                    g.DrawString("PRISM BENCHMARK LAB  /  " + form.task.ToUpperInvariant(), small, accent, 45, 25);
                    g.DrawString("Round " + (form.roundIndex + 1) + " of " + form.rounds, small, muted, 720, 25);
                    if (form.task == "choice") PaintChoice(g, white, muted, title, hero, button);
                    else PaintForm(g, white, muted, title, hero, button, yellow, accent);
                    if (form.status.Length > 0)
                    {
                        using (SolidBrush statusBrush = new SolidBrush(form.statusGood ? Color.FromArgb(74, 222, 128) : Color.FromArgb(248, 113, 113)))
                            g.DrawString(form.status, title, statusBrush, 45, 625);
                    }
                    else g.DrawString(form.task == "choice" ? "Wrong clicks: " + form.wrongClicks : "Submit one exact token and priority", small, muted, 45, 632);
                }
            }

            private void PaintChoice(Graphics g, Brush white, Brush muted, Font title, Font hero, Font button)
            {
                g.DrawString("Click exactly this label:", title, muted, 45, 82);
                g.DrawString(form.targetLabel, hero, white, 45, 118);
                RectangleF[] rects = ChoiceRects(form);
                for (int i = 0; i < rects.Length; i++)
                {
                    RectangleF r = rects[i];
                    using (SolidBrush fill = new SolidBrush(i % 2 == 0 ? Color.FromArgb(30, 64, 175) : Color.FromArgb(49, 46, 129)))
                    using (Pen border = new Pen(Color.FromArgb(96, 165, 250), 2))
                    {
                        g.FillRoundedRectangle(fill, r, 14);
                        g.DrawRoundedRectangle(border, r, 14);
                    }
                    StringFormat centered = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
                    g.DrawString(form.cells[i], button, white, r, centered);
                }
            }

            private void PaintForm(Graphics g, Brush white, Brush muted, Font title, Font hero, Font button, Brush yellow, Brush accent)
            {
                g.DrawString("Copy this token and choose the displayed priority:", title, muted, 45, 82);
                g.DrawString(form.targetToken + "   /   " + form.targetPriority, hero, yellow, 45, 120);
                RectangleF input = InputRect(form);
                using (SolidBrush fill = new SolidBrush(Color.FromArgb(30, 41, 59)))
                using (Pen border = new Pen(Color.FromArgb(96, 165, 250), 3))
                {
                    g.FillRectangle(fill, input); g.DrawRectangle(border, input.X, input.Y, input.Width, input.Height);
                }
                g.DrawString(form.typed.Length == 0 ? "[click and type the token]" : form.typed, hero,
                    form.typed.Length == 0 ? muted : white, input.X + 18, input.Y + 12);
                RectangleF[] priorities = PriorityRects(form);
                for (int i = 0; i < priorities.Length; i++)
                {
                    RectangleF r = priorities[i];
                    bool selected = form.PriorityNames[i] == form.selectedPriority;
                    using (SolidBrush fill = new SolidBrush(selected ? Color.FromArgb(22, 163, 74) : Color.FromArgb(51, 65, 85)))
                        g.FillRoundedRectangle(fill, r, 12);
                    StringFormat centered = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
                    g.DrawString(form.PriorityNames[i], button, white, r, centered);
                }
                RectangleF submit = SubmitRect(form);
                using (SolidBrush fill = new SolidBrush(Color.FromArgb(217, 70, 239))) g.FillRoundedRectangle(fill, submit, 12);
                StringFormat submitFormat = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
                g.DrawString("Submit", button, white, submit, submitFormat);
            }

            protected override void OnMouseDown(MouseEventArgs e)
            {
                base.OnMouseDown(e);
                Focus();
                if (e.Button != MouseButtons.Left || !form.IsAccepting) return;
                PointF point = e.Location;
                if (form.task == "choice")
                {
                    RectangleF[] rects = ChoiceRects(form);
                    for (int i = 0; i < rects.Length; i++) if (rects[i].Contains(point)) { form.ClickChoice(i); return; }
                    return;
                }
                RectangleF[] priorities = PriorityRects(form);
                for (int i = 0; i < priorities.Length; i++) if (priorities[i].Contains(point)) { form.SelectPriority(i); return; }
                if (SubmitRect(form).Contains(point)) form.SubmitForm();
            }

            protected override void OnKeyPress(KeyPressEventArgs e)
            {
                base.OnKeyPress(e);
                if (form.task == "form" && !char.IsControl(e.KeyChar)) { form.AppendTyped(e.KeyChar); e.Handled = true; }
            }

            protected override bool IsInputKey(Keys keyData) { return true; }

            protected override void OnKeyDown(KeyEventArgs e)
            {
                base.OnKeyDown(e);
                if (form.task == "form" && e.KeyCode == Keys.Back) { form.Backspace(); e.Handled = true; }
            }

            private static RectangleF[] ChoiceRects(LabForm owner)
            {
                RectangleF[] rects = new RectangleF[12];
                float margin = 45, gap = 16, width = 210, height = 92;
                for (int i = 0; i < 12; i++)
                    rects[i] = new RectangleF(margin + (i % 4) * (width + gap), 215 + (i / 4) * (height + gap), width, height);
                return rects;
            }

            private static RectangleF InputRect(LabForm owner) { return new RectangleF(45, 280, 890, 72); }
            private static RectangleF[] PriorityRects(LabForm owner) { return new[] { new RectangleF(45, 385, 260, 72), new RectangleF(335, 385, 260, 72), new RectangleF(625, 385, 260, 72) }; }
            private static RectangleF SubmitRect(LabForm owner) { return new RectangleF(45, 505, 250, 72); }
        }
    }

    internal static class GraphicsExtensions
    {
        public static void FillRoundedRectangle(this Graphics g, Brush brush, RectangleF r, float radius)
        {
            using (System.Drawing.Drawing2D.GraphicsPath path = Rounded(r, radius)) g.FillPath(brush, path);
        }

        public static void DrawRoundedRectangle(this Graphics g, Pen pen, RectangleF r, float radius)
        {
            using (System.Drawing.Drawing2D.GraphicsPath path = Rounded(r, radius)) g.DrawPath(pen, path);
        }

        private static System.Drawing.Drawing2D.GraphicsPath Rounded(RectangleF r, float radius)
        {
            float diameter = radius * 2;
            System.Drawing.Drawing2D.GraphicsPath path = new System.Drawing.Drawing2D.GraphicsPath();
            path.AddArc(r.X, r.Y, diameter, diameter, 180, 90);
            path.AddArc(r.Right - diameter, r.Y, diameter, diameter, 270, 90);
            path.AddArc(r.Right - diameter, r.Bottom - diameter, diameter, diameter, 0, 90);
            path.AddArc(r.X, r.Bottom - diameter, diameter, diameter, 90, 90);
            path.CloseFigure();
            return path;
        }
    }

    internal static class Program
    {
        [STAThread]
        private static void Main(string[] args)
        {
            string task = "choice", output = "";
            int seed = 20270102, rounds = 12;
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--task" && i + 1 < args.Length) task = args[++i];
                else if (args[i] == "--seed" && i + 1 < args.Length) seed = int.Parse(args[++i]);
                else if (args[i] == "--rounds" && i + 1 < args.Length) rounds = int.Parse(args[++i]);
                else if (args[i] == "--output" && i + 1 < args.Length) output = args[++i];
            }
            if ((task != "choice" && task != "form") || output.Length == 0 || rounds < 1)
            {
                MessageBox.Show("Use --task choice|form --seed N --rounds N --output file.json", "Prism Benchmark Lab");
                return;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new LabForm(task, seed, rounds, output));
        }
    }
}
