using System;
using System.IO;
using System.Text;
using System.Windows.Forms;
using System.Drawing;

class Receiver : Form {
    private StreamWriter log;
    public Receiver(string logPath) {
        Text = "Sky Receiver (fake)";
        ClientSize = new Size(560, 260);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(24, 34, 58);
        ForeColor = Color.White;
        KeyPreview = true;
        log = new StreamWriter(logPath, true, new UTF8Encoding(false));
        log.AutoFlush = true;
        Label lbl = new Label();
        lbl.Text = "Fake Sky window — waiting for keys...";
        lbl.AutoSize = false;
        lbl.Dock = DockStyle.Fill;
        lbl.TextAlign = ContentAlignment.MiddleCenter;
        lbl.Font = new Font("Microsoft YaHei UI", 16f, FontStyle.Bold);
        lbl.ForeColor = Color.White;
        Controls.Add(lbl);
        KeyDown += delegate(object s, KeyEventArgs e) { log.WriteLine("down\t" + (int)e.KeyCode + "\t" + e.KeyCode.ToString()); };
        KeyUp += delegate(object s, KeyEventArgs e) { log.WriteLine("up\t" + (int)e.KeyCode + "\t" + e.KeyCode.ToString()); };
        Shown += delegate(object s, EventArgs e) { log.WriteLine("shown\t" + DateTime.Now.ToUniversalTime().ToString("o") + "\t" + Handle); };
        FormClosed += delegate(object s, FormClosedEventArgs e) { log.WriteLine("closed"); log.Close(); };
    }
    [STAThread]
    static void Main(string[] args) {
        Application.EnableVisualStyles();
        string logPath = args.Length > 0 ? args[0] : "keys.log";
        Application.Run(new Receiver(logPath));
    }
}
