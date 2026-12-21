using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

[assembly: AssemblyTitle("标小净 1.4.2 单文件版")]
[assembly: AssemblyProduct("标小净")]
[assembly: AssemblyVersion("1.4.2.0")]
[assembly: AssemblyFileVersion("1.4.2.0")]

// This executable has no third-party assembly dependencies. The existing,
// unmodified desktop program runs from a per-user directory, never from RAM.
internal sealed class ReleaseCache {
    const string Entry = "标小净.exe";
    const string Prefix = "BidPrivacy/";
    const int BufferSize = 128 * 1024;
    readonly string home;
    readonly string target;
    readonly List<Item> items = new List<Item>();
    readonly Dictionary<string, Item> files = new Dictionary<string, Item>(StringComparer.OrdinalIgnoreCase);
    readonly HashSet<string> dirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
    readonly Action<string,int> report;
    readonly CancellationToken stop;
    long total;
    class Item {
        public string Name, Hash;
        public long Size;
    }

    public ReleaseCache(Action<string,int> progress, CancellationToken cancel) {
        report = progress;
        stop = cancel;
        string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (String.IsNullOrEmpty(local) || !Path.IsPathRooted(local))
            throw new IOException("找不到当前用户的本地应用目录。");
        home = Path.Combine(local, "BidPrivacy");
        target = Path.Combine(home, "1.4.2-" + Bundle.ZipHash.Substring(0, 16));
    }
    static Stream Resource(string name) {
        var s = Assembly.GetExecutingAssembly().GetManifestResourceStream(name);
        if (s == null) throw new InvalidDataException("缺少运行组件，请重新获取完整的单文件版。");
        return s;
    }
    static string Digest(Stream s) {
        using (var hash = new SHA256Cng())
            return BitConverter.ToString(hash.ComputeHash(s)).Replace("-", "").ToLowerInvariant();
    }
    static bool IsLink(string path) {
        return (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0;
    }
    static void Check(bool ok) {
        if (!ok) throw new InvalidDataException("组件校验失败。请重新获取完整的单文件版。");
    }
    void RememberDirectory(string dir) {
        for (var p = dir; !String.IsNullOrEmpty(p) && dirs.Add(p); p = Path.GetDirectoryName(p)) {}
    }
    void LoadIndex() {
        // LibreOffice creates this empty extension-cache tree during rendering.
        // Any file in it is still unexpected and must fail the inventory check.
        RememberDirectory(@"LibreOffice\share\uno_packages\cache\uno_packages");
        using (var s = Resource("files.tsv")) {
            Check(Digest(s) == Bundle.IndexHash);
            s.Position = 0;
            using (var input = new StreamReader(s, new UTF8Encoding(false, true))) {
                string line;
                while ((line = input.ReadLine()) != null) {
                    string[] f = line.Split('\t');
                    Check(f.Length == 3 && f[0].Length == 64);
                    var item = new Item { Name = f[2].Replace('/', '\\'), Hash = f[0], Size = Int64.Parse(f[1]) };
                    Check(item.Size >= 0 && !Path.IsPathRooted(item.Name));
                    foreach (var part in item.Name.Split('\\'))
                        Check(part.Length > 0 && !part.EndsWith(".") && !part.EndsWith(" ") &&
                              part.IndexOfAny(Path.GetInvalidFileNameChars()) == -1);
                    items.Add(item);
                    files.Add(item.Name, item);
                    RememberDirectory(Path.GetDirectoryName(item.Name));
                    total += item.Size;
                }
            }
        }
        Check(files.ContainsKey(Entry) && files.ContainsKey(@"runtime\python.exe") &&
              files.ContainsKey(@"app\main.py") && files.ContainsKey(@"LibreOffice\program\soffice.com"));
    }
    // Check the file set as well as hashes. Extra modules must not be loaded
    // from the program's search path, and directory junctions are not followed.
    bool Complete(string root) {
        if (!Directory.Exists(root) || IsLink(root)) return false;
        var stack = new Stack<string>();
        stack.Push(root);
        int count = 0;
        while (stack.Count > 0) {
            stop.ThrowIfCancellationRequested();
            foreach (var path in Directory.EnumerateFileSystemEntries(stack.Pop())) {
                var attrs = File.GetAttributes(path);
                if ((attrs & FileAttributes.ReparsePoint) != 0) return false;
                string rel = path.Substring(root.Length + 1);
                if ((attrs & FileAttributes.Directory) != 0) {
                    if (!dirs.Contains(rel)) return false;
                    stack.Push(path);
                } else {
                    if (!files.ContainsKey(rel)) return false;
                    count++;
                }
            }
        }
        if (count != files.Count) return false;
        long done = 0;
        foreach (var item in items) {
            stop.ThrowIfCancellationRequested();
            using (var s = new FileStream(Path.Combine(root, item.Name), FileMode.Open, FileAccess.Read,
                                           FileShare.Read, BufferSize, FileOptions.SequentialScan)) {
                if (s.Length != item.Size || Digest(s) != item.Hash) return false;
            }
            done += item.Size;
            report("正在核对本地组件", (int)(done * 98 / total));
        }
        return true;
    }
    void Unpack(string folder) {
        var buffer = new byte[BufferSize];
        using (var stream = Resource("release.zip")) {
            Check(Digest(stream) == Bundle.ZipHash);
            stream.Position = 0;
            // Some ZIP entries have legacy Chinese names. Entries with the
            // UTF-8 flag are always decoded by ZipArchive as UTF-8.
            using (var zip = new ZipArchive(stream, ZipArchiveMode.Read, true, Encoding.GetEncoding(936))) {
                Check(zip.Entries.Count == items.Count);
                long done = 0;
                for (int i = 0; i < items.Count; i++) {
                    stop.ThrowIfCancellationRequested();
                    var item = items[i];
                    var entry = zip.Entries[i];
                    Check(entry.FullName == Prefix + item.Name.Replace('\\','/') && entry.Length == item.Size);
                    string path = Path.Combine(folder, item.Name);
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using (var input = entry.Open())
                    using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None, BufferSize))
                    using (var hash = new SHA256Cng()) {
                        long written = 0;
                        int n;
                        while ((n = input.Read(buffer, 0, buffer.Length)) > 0) {
                            stop.ThrowIfCancellationRequested();
                            written += n;
                            Check(written <= item.Size);
                            hash.TransformBlock(buffer, 0, n, null, 0);
                            output.Write(buffer, 0, n);
                            done += n;
                            report("正在准备运行组件", 3 + (int)(done * 95 / total));
                        }
                        hash.TransformFinalBlock(buffer, 0, 0);
                        Check(written == item.Size && BitConverter.ToString(hash.Hash).Replace("-", "").ToLowerInvariant() == item.Hash);
                    }
                }
            }
        }
    }
    FileStream WaitForCache() {
        var file = target + ".lock";
        var elapsed = Stopwatch.StartNew();
        while (true) {
            stop.ThrowIfCancellationRequested();
            try {
                return new FileStream(file, FileMode.OpenOrCreate, FileAccess.Write, FileShare.None);
            } catch (IOException ex) {
                int reason = ex.HResult & 0xffff;
                if ((reason != 32 && reason != 33) || elapsed.Elapsed.TotalMinutes > 5) throw;
                report("正在等待上一次启动完成", 0);
                Thread.Sleep(250);
            }
        }
    }
    void Prepare() {
        report("正在核对本地组件", 0);
        if (Complete(target)) return;
        report("正在校验内置程序包", 1);
        var drive = new DriveInfo(Path.GetPathRoot(home));
        if (drive.IsReady && drive.AvailableFreeSpace < total + 64L * 1024 * 1024)
            throw new IOException("本地空间不足。请在系统盘预留至少 1 GB 后重试。");
        string staging = Path.Combine(home, "tmp-" + Guid.NewGuid().ToString("N").Substring(0, 16));
        string saved = null;
        if (Directory.Exists(staging)) throw new IOException("准备目录已存在，请重新启动。");
        Directory.CreateDirectory(staging);
        try {
            Unpack(staging);
            stop.ThrowIfCancellationRequested();
            if (Directory.Exists(target)) {
                // Preserve unexpected files. Never overwrite user additions.
                saved = target + ".old-" + Guid.NewGuid().ToString("N").Substring(0, 12);
                Directory.Move(target, saved);
            }
            try {
                Directory.Move(staging, target);
            } catch {
                if (saved != null && !Directory.Exists(target)) Directory.Move(saved, target);
                throw;
            }
        } finally {
            // Only clean up the temporary directory created by this invocation.
            try {
                if (Directory.Exists(staging) && Path.GetDirectoryName(Path.GetFullPath(staging)) == home &&
                    Path.GetFileName(staging).StartsWith("tmp-") && !IsLink(staging))
                    Directory.Delete(staging, true);
            } catch (IOException) {} catch (UnauthorizedAccessException) {}
        }
    }
    public void Start() {
        LoadIndex();
        Directory.CreateDirectory(home);
        if (IsLink(home)) throw new IOException("本地组件目录是链接，请检查目录 " + home);
        using (WaitForCache()) {
            Prepare();
            stop.ThrowIfCancellationRequested();
            report("正在打开标小净", 100);
            var info = new ProcessStartInfo {
                FileName = Path.Combine(target, Entry), WorkingDirectory = target, UseShellExecute = false
            };
            info.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            using (var launched = Process.Start(info)) {
                if (launched == null) throw new IOException("未能启动主程序，请检查本机运行环境。");
            }
        }
    }
}

internal sealed class StartupForm : Form {
    readonly CancellationTokenSource stop = new CancellationTokenSource();
    readonly Label status, percent;
    readonly Panel rail, fill;
    bool finished;
    int last = -1;
    string message = "";
    public StartupForm() {
        Text = "标小净 1.4.2";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleDimensions = new SizeF(96,96);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(426,158);
        BackColor = Color.White;
        ForeColor = Color.FromArgb(19,43,80);
        Font = new Font("Microsoft YaHei UI", 10);
        var blue = Color.FromArgb(36,91,228);
        Controls.Add(new PictureBox { Image = new Icon(Icon, 40,40).ToBitmap(), SizeMode = PictureBoxSizeMode.Zoom,
            Bounds = new Rectangle(25,22,38,38) });
        Controls.Add(new Label { Text = "标小净", Bounds = new Rectangle(72,20,220,40),
            Font = new Font(Font.FontFamily,15,FontStyle.Bold), TextAlign = ContentAlignment.MiddleLeft });
        status = new Label { Text = "正在启动", Bounds = new Rectangle(25,73,302,28), TextAlign = ContentAlignment.MiddleLeft };
        percent = new Label { Bounds = new Rectangle(329,73,72,28), ForeColor = blue, TextAlign = ContentAlignment.MiddleRight };
        rail = new Panel { Bounds = new Rectangle(28,111,370,6), BackColor = Color.FromArgb(230,237,250) };
        fill = new Panel { Dock = DockStyle.Left, Width = 0, BackColor = blue };
        rail.Controls.Add(fill);
        Controls.AddRange(new Control[] { status, percent, rail });
        Shown += Run;
        FormClosing += (s,e) => {
            if (!finished) { e.Cancel = true; stop.Cancel(); status.Text = "正在取消启动"; }
        };
    }
    void Report(string text, int value) {
        if (message == text && last == value) return;
        last = value;
        message = text;
        BeginInvoke(new Action(() => {
            if (stop.IsCancellationRequested) return;
            status.Text = text;
            percent.Text = value + "%";
            fill.Width = rail.ClientSize.Width * value / 100;
        }));
    }
    async void Run(object sender, EventArgs args) {
        try {
            await Task.Run(() => new ReleaseCache(Report, stop.Token).Start());
        } catch (OperationCanceledException) {
            Environment.ExitCode = 2;
        } catch (Exception error) {
            Environment.ExitCode = 1;
            MessageBox.Show(this, "启动未完成。\n\n" + error.Message + "\n\n请关闭已打开的同版程序后重试。",
                Text, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        } finally {
            finished = true;
            Close();
        }
    }
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [STAThread] static void Main() {
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var window = new StartupForm()) Application.Run(window);
    }
}
