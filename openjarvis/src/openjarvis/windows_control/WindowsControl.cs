// Native Windows transport for the Supervisor-authorized desktop tools.
// Build with build.ps1. C# 5 / .NET Framework 4; no downloads or UIAccess.
// The caller owns approvals/audit. This helper independently enforces exact
// executable, task, window, foreground, UIA target, and input-session bounds.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Automation;
using System.Windows.Forms;
using Point = System.Drawing.Point;
using Rectangle = System.Drawing.Rectangle;

namespace Thozha.WindowsControl
{
    internal sealed class Stop : Exception
    {
        internal Stop(string code) : base(code) { }
    }

    internal static class Contract
    {
        internal static Dictionary<string, object> Object(params object[] entries)
        {
            var value = new Dictionary<string, object>(StringComparer.Ordinal);
            for (int i = 0; i < entries.Length; i += 2)
                value.Add((string)entries[i], entries[i + 1]);
            return value;
        }

        internal static void Require(bool condition, string code)
        {
            if (!condition) throw new Stop(code);
        }

        internal static Dictionary<string, object> Map(object value)
        {
            var map = value as Dictionary<string, object>;
            Require(map != null, "REQUEST_INVALID");
            return map;
        }

        internal static object Get(Dictionary<string, object> map, string key)
        {
            object value;
            return map.TryGetValue(key, out value) ? value : null;
        }

        internal static string Text(Dictionary<string, object> map, string key, int max, bool empty)
        {
            string value = Get(map, key) as string;
            Require(value != null && value.Length <= max && (empty || value.Trim().Length > 0), "REQUEST_INVALID");
            return value;
        }

        internal static long Integer(Dictionary<string, object> map, string key, long min, long max)
        {
            object value = Get(map, key);
            Require(value is int || value is long, "REQUEST_INVALID");
            long number = Convert.ToInt64(value, CultureInfo.InvariantCulture);
            Require(number >= min && number <= max, "REQUEST_INVALID");
            return number;
        }

        internal static double Number(Dictionary<string, object> map, string key)
        {
            object value = Get(map, key);
            Require(value is int || value is long || value is decimal || value is double, "REQUEST_INVALID");
            double number = Convert.ToDouble(value, CultureInfo.InvariantCulture);
            Require(!Double.IsNaN(number) && !Double.IsInfinity(number), "REQUEST_INVALID");
            return number;
        }

        internal static void Keys(Dictionary<string, object> map, params string[] allowed)
        {
            var keys = new HashSet<string>(allowed, StringComparer.Ordinal);
            Require(map.Keys.All(keys.Contains), "REQUEST_INVALID");
        }

        internal static string Bounded(string value, int length)
        {
            value = value ?? "";
            return value.Length <= length ? value : value.Substring(0, length);
        }

        internal static Point ScreenshotPoint(int x, int y, int width, int height, double scale, int left, int top)
        {
            Require(width > 0 && width <= 4000 && height > 0 && height <= 4000 &&
                x >= 0 && x < width && y >= 0 && y < height && scale > 0 && scale <= 1 &&
                !Double.IsNaN(scale) && !Double.IsInfinity(scale), "COORDINATE_OUTSIDE_OBSERVED_WINDOW");
            return new Point(checked(left + (int)Math.Floor(x / scale)), checked(top + (int)Math.Floor(y / scale)));
        }

        internal static Dictionary<string, string> Apps(object value)
        {
            var mapping = Map(value);
            Require(mapping.Count <= 30, "APP_CONFIGURATION_INVALID");
            var paths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var result = new Dictionary<string, string>(StringComparer.Ordinal);
            foreach (var pair in mapping)
            {
                string path = pair.Value as string;
                Require(Regex.IsMatch(pair.Key, @"\A[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]*){2,}\z") && pair.Key.Length <= 255 &&
                    path != null && path.Length <= 512 && Regex.IsMatch(path, @"\A[A-Za-z]:\\") &&
                    path.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) &&
                    !path.Any(c => c < 32) && path.Substring(2).IndexOfAny(new[] { ':', '*', '?', '"', '<', '>', '|' }) < 0 &&
                    !path.Split('\\', '/').Contains(".."), "APP_CONFIGURATION_INVALID");
                string full = Path.GetFullPath(path);
                foreach (string part in path.Substring(3).Split('\\', '/'))
                {
                    string stem = part.Split('.')[0].ToUpperInvariant();
                    Require(!part.EndsWith(".", StringComparison.Ordinal) && !part.EndsWith(" ", StringComparison.Ordinal) &&
                        !new[] { "CON", "PRN", "AUX", "NUL" }.Contains(stem) &&
                        !Regex.IsMatch(stem, @"\A(?:COM|LPT)[1-9]\z"), "APP_CONFIGURATION_INVALID");
                }
                Require(paths.Add(full), "APP_CONFIGURATION_INVALID");
                result.Add(pair.Key, full);
            }
            return result;
        }
    }

    internal static class Native
    {
        [StructLayout(LayoutKind.Sequential)] internal struct Rect
        {
            internal int Left, Top, Right, Bottom;
            internal Rectangle Bounds { get { return Rectangle.FromLTRB(Left, Top, Right, Bottom); } }
        }
        [StructLayout(LayoutKind.Sequential)] internal struct MouseInput
        {
            internal int X, Y;
            internal uint Data, Flags, Time;
            internal UIntPtr Extra;
        }
        [StructLayout(LayoutKind.Sequential)] internal struct KeyInput
        {
            internal ushort Key, Scan;
            internal uint Flags, Time;
            internal UIntPtr Extra;
        }
        [StructLayout(LayoutKind.Explicit)] internal struct InputUnion
        {
            [FieldOffset(0)] internal MouseInput Mouse;
            [FieldOffset(0)] internal KeyInput Key;
        }
        [StructLayout(LayoutKind.Sequential)] internal struct Input
        {
            internal uint Type;
            internal InputUnion Data;
        }
        [StructLayout(LayoutKind.Sequential)] internal struct LastInput
        {
            internal uint Size, Time;
        }
        internal delegate bool EnumWindow(IntPtr handle, IntPtr param);
        [DllImport("user32.dll")] internal static extern bool EnumWindows(EnumWindow callback, IntPtr param);
        [DllImport("user32.dll")] internal static extern bool IsWindowVisible(IntPtr handle);
        [DllImport("user32.dll")] internal static extern bool IsIconic(IntPtr handle);
        [DllImport("user32.dll")] internal static extern bool IsWindow(IntPtr handle);
        [DllImport("user32.dll")] internal static extern bool GetWindowRect(IntPtr handle, out Rect rect);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] internal static extern int GetWindowText(IntPtr handle, StringBuilder text, int length);
        [DllImport("user32.dll")] internal static extern uint GetWindowThreadProcessId(IntPtr handle, out uint process);
        [DllImport("user32.dll")] internal static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] internal static extern bool SetForegroundWindow(IntPtr handle);
        [DllImport("user32.dll")] internal static extern IntPtr GetAncestor(IntPtr handle, uint flags);
        [DllImport("user32.dll")] internal static extern IntPtr MonitorFromWindow(IntPtr handle, uint flags);
        [DllImport("user32.dll")] internal static extern uint GetDpiForWindow(IntPtr handle);
        [DllImport("user32.dll")] internal static extern bool SetProcessDpiAwarenessContext(IntPtr context);
        [DllImport("user32.dll")] internal static extern IntPtr GetThreadDpiAwarenessContext();
        [DllImport("user32.dll")] internal static extern bool AreDpiAwarenessContextsEqual(IntPtr first, IntPtr second);
        [DllImport("user32.dll")] internal static extern bool PrintWindow(IntPtr handle, IntPtr dc, uint flags);
        [DllImport("user32.dll")] internal static extern uint SendInput(uint count, Input[] inputs, int size);
        [DllImport("user32.dll")] internal static extern int GetSystemMetrics(int index);
        [DllImport("user32.dll")] internal static extern bool GetCursorPos(out Point point);
        [DllImport("user32.dll")] internal static extern bool GetLastInputInfo(ref LastInput info);
        [DllImport("user32.dll")] internal static extern short GetAsyncKeyState(int key);
        [DllImport("user32.dll")] internal static extern IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] internal static extern bool GetUserObjectInformation(IntPtr handle, int index, StringBuilder text, uint length, out uint needed);
        [DllImport("user32.dll")] internal static extern bool CloseDesktop(IntPtr handle);
        [DllImport("kernel32.dll")] internal static extern IntPtr OpenProcess(uint access, bool inherit, uint process);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] internal static extern bool QueryFullProcessImageName(IntPtr handle, int flags, StringBuilder text, ref int length);
        [DllImport("kernel32.dll")] internal static extern bool ProcessIdToSessionId(uint process, out uint session);
        [DllImport("kernel32.dll")] internal static extern bool CloseHandle(IntPtr handle);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] internal static extern uint GetDriveType(string root);
        [DllImport("advapi32.dll")] internal static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
        [DllImport("advapi32.dll")] internal static extern bool GetTokenInformation(IntPtr token, int information, out int value, int length, out int returned);

        internal static uint LastActivity()
        {
            var input = new LastInput { Size = (uint)Marshal.SizeOf(typeof(LastInput)) };
            Contract.Require(GetLastInputInfo(ref input), "INPUT_STATE_UNAVAILABLE");
            return input.Time;
        }

        internal static void Desktop()
        {
            Contract.Require(Environment.UserInteractive && Process.GetCurrentProcess().SessionId != 0, "INTERACTIVE_DESKTOP_REQUIRED");
            IntPtr desktop = OpenInputDesktop(0, false, 1); // DESKTOP_READOBJECTS, never switch desktops.
            Contract.Require(desktop != IntPtr.Zero, "SECURE_DESKTOP_BLOCKED");
            try
            {
                var name = new StringBuilder(256);
                uint needed;
                Contract.Require(GetUserObjectInformation(desktop, 2, name, 512, out needed) &&
                    String.Equals(name.ToString(), "Default", StringComparison.Ordinal), "SECURE_DESKTOP_BLOCKED");
            }
            finally { CloseDesktop(desktop); }
        }

        internal static string ProcessPath(uint process)
        {
            uint session;
            Contract.Require(ProcessIdToSessionId(process, out session) && session == (uint)Process.GetCurrentProcess().SessionId,
                "FOREIGN_SESSION_BLOCKED");
            IntPtr handle = OpenProcess(0x1000, false, process); // QUERY_LIMITED_INFORMATION.
            Contract.Require(handle != IntPtr.Zero, "PROCESS_IDENTITY_UNAVAILABLE");
            try
            {
                IntPtr token;
                Contract.Require(OpenProcessToken(handle, 8, out token), "PROCESS_IDENTITY_UNAVAILABLE");
                try
                {
                    int elevated, returned;
                    Contract.Require(GetTokenInformation(token, 20, out elevated, 4, out returned) && elevated == 0,
                        "ELEVATED_PROCESS_BLOCKED");
                    using (var identity = new WindowsIdentity(token))
                    using (var owner = WindowsIdentity.GetCurrent())
                        Contract.Require(identity.User != null && owner.User != null && identity.User == owner.User, "FOREIGN_USER_BLOCKED");
                }
                finally { CloseHandle(token); }
                int length = 32768;
                var path = new StringBuilder(length);
                Contract.Require(QueryFullProcessImageName(handle, 0, path, ref length), "PROCESS_IDENTITY_UNAVAILABLE");
                return Path.GetFullPath(path.ToString());
            }
            finally { CloseHandle(handle); }
        }

        internal static void NoHeldInput()
        {
            for (int key = 1; key < 255; key++)
                Contract.Require((GetAsyncKeyState(key) & 0x8000) == 0, "HUMAN_INPUT_ACTIVE");
        }

        internal static uint Idle()
        {
            Desktop();
            NoHeldInput();
            uint last = LastActivity();
            Contract.Require(unchecked((uint)Environment.TickCount - last) >= 650, "HUMAN_INPUT_ACTIVE");
            return last;
        }

        internal static void Guard(Window window, uint last)
        {
            Desktop();
            NoHeldInput();
            Contract.Require(last == LastActivity(), "HUMAN_INPUT_INTERRUPTED");
            Contract.Require(GetForegroundWindow() == window.Handle, "FOREGROUND_WINDOW_CHANGED");
            window.Revalidate();
        }

        internal static Input Move(Point point)
        {
            int left = GetSystemMetrics(76), top = GetSystemMetrics(77);
            int width = GetSystemMetrics(78), height = GetSystemMetrics(79);
            Contract.Require(width > 1 && height > 1 && point.X >= left && point.X < left + width &&
                point.Y >= top && point.Y < top + height, "COORDINATE_OUTSIDE_DESKTOP");
            // Absolute virtual-desktop coordinates, including negative monitor origins.
            return new Input { Type = 0, Data = new InputUnion { Mouse = new MouseInput {
                X = (int)Math.Round((point.X - left) * 65535.0 / (width - 1)),
                Y = (int)Math.Round((point.Y - top) * 65535.0 / (height - 1)), Flags = 0xC001 } } };
        }

        internal static Input Mouse(uint flags, uint data)
        {
            return new Input { Type = 0, Data = new InputUnion { Mouse = new MouseInput { Flags = flags, Data = data } } };
        }

        internal static Input Key(ushort key, ushort scan, uint flags)
        {
            return new Input { Type = 1, Data = new InputUnion { Key = new KeyInput { Key = key, Scan = scan, Flags = flags } } };
        }

        internal static void Emit(List<Input> inputs)
        {
            Contract.Require(inputs.Count > 0 && inputs.Count <= 2200, "INPUT_LIMIT_EXCEEDED");
            // Never retry a partial input batch. UIPI remains enforced by Windows.
            uint count = SendInput((uint)inputs.Count, inputs.ToArray(), Marshal.SizeOf(typeof(Input)));
            if (count != inputs.Count)
            {
                // Best-effort release of only keys/buttons pressed by the accepted
                // prefix. Do not repeat movement, clicks, text, or the original batch.
                var held = new Dictionary<string, Input>();
                bool left = false, right = false;
                for (int i = 0; i < count && i < inputs.Count; i++)
                {
                    var input = inputs[i];
                    if (input.Type == 1)
                    {
                        string id = input.Data.Key.Key + ":" + input.Data.Key.Scan;
                        if ((input.Data.Key.Flags & 2) != 0) held.Remove(id);
                        else held[id] = Key(input.Data.Key.Key, input.Data.Key.Scan, input.Data.Key.Flags | 2);
                    }
                    else
                    {
                        if ((input.Data.Mouse.Flags & 2) != 0) left = true;
                        if ((input.Data.Mouse.Flags & 4) != 0) left = false;
                        if ((input.Data.Mouse.Flags & 8) != 0) right = true;
                        if ((input.Data.Mouse.Flags & 16) != 0) right = false;
                    }
                }
                var release = held.Values.ToList();
                if (left) release.Add(Mouse(4, 0));
                if (right) release.Add(Mouse(16, 0));
                if (release.Count > 0) SendInput((uint)release.Count, release.ToArray(), Marshal.SizeOf(typeof(Input)));
                throw new Stop("INPUT_DISPATCH_INCOMPLETE");
            }
        }
    }

    internal sealed class Window
    {
        internal string App, Path, Title;
        internal IntPtr Handle;
        internal int Pid;
        internal Rectangle Bounds;
        internal uint Dpi;
        internal long Monitor;

        internal void Revalidate()
        {
            uint pid;
            Native.GetWindowThreadProcessId(Handle, out pid);
            Native.Rect rectangle;
            var title = new StringBuilder(1024);
            Native.GetWindowText(Handle, title, title.Capacity);
            Contract.Require(Native.IsWindow(Handle) && Native.IsWindowVisible(Handle) && !Native.IsIconic(Handle) &&
                pid == Pid && title.ToString() == Title && Native.GetWindowRect(Handle, out rectangle) &&
                rectangle.Bounds == Bounds && Native.GetDpiForWindow(Handle) == Dpi &&
                Native.MonitorFromWindow(Handle, 2).ToInt64() == Monitor &&
                String.Equals(Native.ProcessPath(pid), Path, StringComparison.OrdinalIgnoreCase), "WINDOW_IDENTITY_CHANGED");
        }

        internal Dictionary<string, object> Metadata()
        {
            return Contract.Object("id", Handle.ToInt64(), "title", Title, "pid", Pid,
                "displayId", Monitor, "dpi", Dpi, "bounds", Contract.Object("x", Bounds.X, "y", Bounds.Y,
                "width", Bounds.Width, "height", Bounds.Height), "coordinateSpace", "physical_screen_pixels");
        }
    }

    internal sealed class Node
    {
        internal int Id;
        internal string Role, Label, Identifier, Value, Runtime;
        internal bool Password, Enabled;
        internal Rectangle Bounds;
        internal AutomationElement Element;

        internal Dictionary<string, object> Data()
        {
            return Contract.Object("id", Id, "role", Role, "label", Label, "identifier", Identifier,
                "value", Password ? "" : Value, "enabled", Enabled, "secure", Password,
                "bounds", Contract.Object("x", Bounds.X, "y", Bounds.Y, "width", Bounds.Width, "height", Bounds.Height),
                "coordinateSpace", "physical_screen_pixels");
        }

        internal string Field(string name)
        {
            if (name == "role") return Role;
            if (name == "label") return Label;
            if (name == "identifier") return Identifier;
            throw new Stop("SELECTOR_INVALID");
        }
    }

    internal sealed class Snapshot
    {
        internal Window Window;
        internal List<Node> Nodes = new List<Node>();
        internal bool Truncated;
        internal Dictionary<string, object> Picture;
        internal DateTime Captured;

        internal Dictionary<string, object> Data()
        {
            return Contract.Object("app", Window.App, "pid", Window.Pid, "nodes", Nodes.Select(n => n.Data()).ToArray(),
                "windows", new[] { Window.Metadata() }, "truncated", Truncated, "platform", "windows");
        }

        internal List<Node> Select(Dictionary<string, object> selector)
        {
            Contract.Keys(selector, "field", "value");
            string field = Contract.Text(selector, "field", 20, false);
            Contract.Require(new[] { "role", "label", "identifier" }.Contains(field), "SELECTOR_INVALID");
            string value = Contract.Text(selector, "value", 200, false);
            return Nodes.Where(n => String.Equals(n.Field(field), value, StringComparison.OrdinalIgnoreCase)).ToList();
        }

        internal Node Unique(Dictionary<string, object> selector)
        {
            Contract.Require(!Truncated, "ACCESSIBILITY_TREE_INCOMPLETE");
            var found = Select(selector);
            Contract.Require(found.Count == 1, "TARGET_NOT_UNIQUE");
            return found[0];
        }

        internal bool Assert(Dictionary<string, object> assertion)
        {
            Contract.Keys(assertion, "selector", "exists", "valueContains");
            var matches = Select(Contract.Map(Contract.Get(assertion, "selector")));
            object exists = Contract.Get(assertion, "exists");
            Contract.Require(exists == null || exists is bool, "ASSERTION_INVALID");
            if (exists is bool && !(bool)exists) return matches.Count == 0;
            if (matches.Count != 1 || matches[0].Password) return false;
            if (!assertion.ContainsKey("valueContains")) return true;
            string expected = Contract.Text(assertion, "valueContains", 200, true).Trim();
            string actual = (matches[0].Value ?? "").Trim();
            if (expected.Length == 0 || actual.Length == 0) return false;
            return String.Equals(actual, expected, StringComparison.OrdinalIgnoreCase) ||
                (expected.Length >= 8 && actual.IndexOf(expected, StringComparison.OrdinalIgnoreCase) >= 0) ||
                Regex.IsMatch(actual, @"(?<!\w)" + Regex.Escape(expected) + @"(?!\w)", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
        }
    }

    // An owned, non-activating and click-through overlay. It only paints; it
    // never moves the actual cursor. All native input remains in the main MTA.
    internal sealed class Ghost : IDisposable
    {
        private readonly ManualResetEvent ready = new ManualResetEvent(false);
        private Thread thread;
        private GhostForm form;
        private Exception failure;
        private volatile bool stopping;

        internal Ghost(Point target, Rectangle bounds)
        {
            Point start;
            Contract.Require(Native.GetCursorPos(out start), "CURSOR_UNAVAILABLE");
            bool reduced = Environment.GetEnvironmentVariable("THOZHA_WINDOWS_REDUCED_MOTION") == "1";
            thread = new Thread(delegate()
            {
                try
                {
                    form = new GhostForm(start, target, bounds, reduced);
                    if (stopping) { form.Dispose(); ready.Set(); return; }
                    form.Shown += delegate { ready.Set(); if (stopping) form.Close(); };
                    Application.Run(form);
                }
                catch (Exception error) { failure = error; ready.Set(); }
            });
            thread.IsBackground = true;
            thread.SetApartmentState(ApartmentState.STA);
            thread.Start();
            if (!ready.WaitOne(1500) || failure != null || form == null)
            {
                Dispose();
                throw new Stop("VISIBLE_OVERLAY_UNAVAILABLE");
            }
            Thread.Sleep(350); // show the intended target before any input.
        }

        public void Dispose()
        {
            stopping = true;
            if (form != null && form.IsHandleCreated && !form.IsDisposed)
                try { form.BeginInvoke(new Action(form.Close)); } catch (InvalidOperationException) { }
            if (thread != null && thread != Thread.CurrentThread) thread.Join(1000);
            // Keep the wait handle alive if a slow UI initialization is finishing.
        }
    }

    internal sealed class GhostForm : Form
    {
        private readonly Point start, target;
        private readonly Rectangle targetBounds;
        private readonly bool reduced;
        private readonly Stopwatch elapsed = Stopwatch.StartNew();
        private readonly System.Windows.Forms.Timer timer;

        internal GhostForm(Point start, Point target, Rectangle bounds, bool reduced)
        {
            this.start = start; this.target = target; this.targetBounds = bounds; this.reduced = reduced;
            AutoScaleMode = AutoScaleMode.None;
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = true;
            BackColor = Color.Magenta;
            TransparencyKey = Color.Magenta;
            DoubleBuffered = true;
            StartPosition = FormStartPosition.Manual;
            Bounds = Screen.FromPoint(target).Bounds;
            timer = new System.Windows.Forms.Timer { Interval = 16 };
            timer.Tick += delegate { Invalidate(); };
            timer.Start();
        }

        protected override bool ShowWithoutActivation { get { return true; } }
        protected override CreateParams CreateParams
        {
            get
            {
                var value = base.CreateParams;
                value.ExStyle |= 0x08000000 | 0x00000080 | 0x00000020 | 0x00080000;
                return value; // NOACTIVATE | TOOLWINDOW | TRANSPARENT | LAYERED.
            }
        }

        protected override void WndProc(ref Message message)
        {
            if (message.Msg == 0x84) { message.Result = new IntPtr(-1); return; } // HTTRANSPARENT.
            if (message.Msg == 0x21) { message.Result = new IntPtr(3); return; } // MA_NOACTIVATE.
            base.WndProc(ref message);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            var rectangle = targetBounds;
            rectangle.Offset(-Bounds.Left, -Bounds.Top);
            double fraction = reduced ? 1 : Math.Min(1, elapsed.Elapsed.TotalMilliseconds / 240);
            float x = (float)(start.X + (target.X - start.X) * fraction - Bounds.Left);
            float y = (float)(start.Y + (target.Y - start.Y) * fraction - Bounds.Top);
            using (var pen = new Pen(Color.Cyan, 3))
            using (var dark = new SolidBrush(Color.FromArgb(20, 35, 45)))
            using (var text = new SolidBrush(Color.White))
            {
                if (rectangle.Width > 0 && rectangle.Height > 0) e.Graphics.DrawRectangle(pen, rectangle);
                e.Graphics.FillEllipse(dark, x - 10, y - 10, 20, 20);
                e.Graphics.DrawEllipse(pen, x - 10, y - 10, 20, 20);
                e.Graphics.DrawLine(pen, x, y - 16, x, y + 16);
                e.Graphics.DrawLine(pen, x - 16, y, x + 16, y);
                float labelX = Math.Max(6, Math.Min(ClientSize.Width - 185, x + 24));
                float labelY = Math.Max(6, Math.Min(ClientSize.Height - 32, y + 24));
                e.Graphics.FillRectangle(dark, labelX, labelY, 180, 27);
                e.Graphics.DrawString("Thozha · approved target", SystemFonts.MessageBoxFont, text, labelX + 6, labelY + 5);
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) timer.Dispose();
            base.Dispose(disposing);
        }
    }

    internal sealed class Controller
    {
        private readonly Dictionary<string, string> apps;
        private Snapshot lastVisual;
        private static readonly Regex sensitive = new Regex(@"password|passcode|one[- ]time|\bOTP\b|api[_ -]?key|\bupi\b|payment", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

        internal Controller(Dictionary<string, string> apps) { this.apps = apps; }

        private List<Window> Windows(string app, int pid, string title)
        {
            string path;
            Contract.Require(apps.TryGetValue(app, out path), "APP_NOT_AUTHORIZED");
            var windows = new List<Window>();
            Native.EnumWindows(delegate(IntPtr handle, IntPtr parameter)
            {
                if (!Native.IsWindowVisible(handle) || Native.IsIconic(handle)) return true;
                uint actualPid;
                Native.GetWindowThreadProcessId(handle, out actualPid);
                if (actualPid == 0 || (pid > 0 && actualPid != pid)) return true;
                try
                {
                    if (!String.Equals(Native.ProcessPath(actualPid), path, StringComparison.OrdinalIgnoreCase)) return true;
                    var actualTitle = new StringBuilder(1024);
                    Native.GetWindowText(handle, actualTitle, actualTitle.Capacity);
                    if (actualTitle.Length == 0 || (title != null && actualTitle.ToString() != title)) return true;
                    Native.Rect rectangle;
                    if (!Native.GetWindowRect(handle, out rectangle) || rectangle.Bounds.Width <= 0 || rectangle.Bounds.Height <= 0) return true;
                    windows.Add(new Window { App = app, Path = path, Handle = handle, Pid = (int)actualPid,
                        Title = actualTitle.ToString(), Bounds = rectangle.Bounds, Dpi = Native.GetDpiForWindow(handle),
                        Monitor = Native.MonitorFromWindow(handle, 2).ToInt64() });
                }
                catch (Stop) { } // Never disclose or operate inaccessible/foreign/elevated processes.
                return windows.Count < 100;
            }, IntPtr.Zero);
            return windows;
        }

        private Window SelectWindow(Dictionary<string, object> args)
        {
            string app = Contract.Text(args, "app", 255, false);
            int pid = args.ContainsKey("pid") ? (int)Contract.Integer(args, "pid", 1, Int32.MaxValue) : 0;
            string title = args.ContainsKey("windowTitle") ? Contract.Text(args, "windowTitle", 200, false) : null;
            var found = Windows(app, pid, title);
            Contract.Require(found.Count == 1, found.Count == 0 ? "EXACT_WINDOW_UNAVAILABLE" : "EXACT_WINDOW_REQUIRED");
            Contract.Require(found[0].Dpi > 0, "DPI_STATE_UNAVAILABLE");
            return found[0];
        }

        private static string Role(ControlType type)
        {
            if (type == ControlType.Button) return "AXButton";
            if (type == ControlType.Edit) return "AXTextField";
            if (type == ControlType.Text) return "AXStaticText";
            if (type == ControlType.Hyperlink) return "AXLink";
            if (type == ControlType.CheckBox) return "AXCheckBox";
            if (type == ControlType.RadioButton) return "AXRadioButton";
            if (type == ControlType.ComboBox) return "AXComboBox";
            if (type == ControlType.Document) return "AXTextArea";
            if (type == ControlType.Window) return "AXWindow";
            if (type == ControlType.MenuItem) return "AXMenuItem";
            if (type == ControlType.TabItem) return "AXTab";
            if (type == ControlType.ListItem || type == ControlType.DataItem) return "AXRow";
            if (type == ControlType.Slider) return "AXSlider";
            if (type == ControlType.ScrollBar) return "AXScrollBar";
            return "AXGroup";
        }

        private static string Runtime(AutomationElement element)
        {
            int[] runtime = element.GetRuntimeId();
            Contract.Require(runtime != null && runtime.Length > 0 && runtime.Length <= 64, "ACCESSIBILITY_ID_UNAVAILABLE");
            return String.Join(".", runtime.Select(n => n.ToString(CultureInfo.InvariantCulture)).ToArray());
        }

        private static Snapshot Observe(Window window)
        {
            Native.Desktop();
            window.Revalidate();
            var state = new Snapshot { Window = window };
            var root = AutomationElement.FromHandle(window.Handle);
            Contract.Require(root != null && root.Current.ProcessId == window.Pid, "ACCESSIBILITY_UNAVAILABLE");
            var pending = new Queue<AutomationElement>();
            var visited = new HashSet<string>(StringComparer.Ordinal);
            var timer = Stopwatch.StartNew();
            pending.Enqueue(root);
            while (pending.Count > 0 && state.Nodes.Count < 1500 && timer.ElapsedMilliseconds < 5000)
            {
                var element = pending.Dequeue();
                var current = element.Current;
                if (current.ProcessId != window.Pid) continue;
                string runtime = Runtime(element);
                if (!visited.Add(runtime)) continue;
                var rect = current.BoundingRectangle;
                Rectangle bounds = rect.IsEmpty ? Rectangle.Empty : new Rectangle(
                    (int)Math.Floor(rect.X), (int)Math.Floor(rect.Y), (int)Math.Ceiling(rect.Width), (int)Math.Ceiling(rect.Height));
                string value = "";
                object pattern;
                bool password = current.IsPassword || sensitive.IsMatch(current.Name ?? "") || sensitive.IsMatch(current.AutomationId ?? "");
                if (!password)
                {
                    if (element.TryGetCurrentPattern(ValuePattern.Pattern, out pattern)) value = ((ValuePattern)pattern).Current.Value;
                    else if (current.ControlType == ControlType.Text) value = current.Name;
                    else if (element.TryGetCurrentPattern(TogglePattern.Pattern, out pattern)) value = ((TogglePattern)pattern).Current.ToggleState.ToString();
                }
                state.Nodes.Add(new Node { Id = state.Nodes.Count + 1, Element = element, Runtime = runtime,
                    Role = Role(current.ControlType), Label = Contract.Bounded(current.Name, 200),
                    Identifier = Contract.Bounded(current.AutomationId, 200), Value = Contract.Bounded(value, 1000),
                    Password = password, Enabled = current.IsEnabled && !current.IsOffscreen, Bounds = bounds });
                // Bounds every traversal, including providers with enormous sibling lists.
                var child = TreeWalker.ControlViewWalker.GetFirstChild(element);
                while (child != null && pending.Count + state.Nodes.Count < 1500 && timer.ElapsedMilliseconds < 5000)
                {
                    pending.Enqueue(child);
                    child = TreeWalker.ControlViewWalker.GetNextSibling(child);
                }
                if (child != null) state.Truncated = true;
            }
            state.Truncated |= pending.Count > 0;
            window.Revalidate();
            return state;
        }

        private static Dictionary<string, object> Capture(Snapshot state)
        {
            Contract.Require(!state.Truncated, "ACCESSIBILITY_TREE_INCOMPLETE");
            Window window = state.Window;
            window.Revalidate();
            Rectangle bounds = window.Bounds;
            Contract.Require(bounds.Width <= 8192 && bounds.Height <= 8192 && (long)bounds.Width * bounds.Height <= 25000000,
                "SCREENSHOT_LIMIT_EXCEEDED");
            double scale = Math.Min(1, 1600.0 / Math.Max(bounds.Width, bounds.Height));
            int width = Math.Max(1, (int)Math.Floor(bounds.Width * scale));
            int height = Math.Max(1, (int)Math.Floor(bounds.Height * scale));
            string encoded;
            using (var source = new Bitmap(bounds.Width, bounds.Height, PixelFormat.Format32bppRgb))
            {
                using (var graphics = Graphics.FromImage(source))
                {
                    IntPtr dc = graphics.GetHdc();
                    bool captured;
                    try { captured = Native.PrintWindow(window.Handle, dc, 0); }
                    finally { graphics.ReleaseHdc(dc); }
                    Contract.Require(captured, "EXACT_WINDOW_CAPTURE_UNAVAILABLE");
                    // No desktop BitBlt fallback: other apps' pixels are never sampled.
                    foreach (var node in state.Nodes.Where(n => n.Password))
                    {
                        var rectangle = Rectangle.Intersect(node.Bounds, bounds);
                        rectangle.Offset(-bounds.Left, -bounds.Top);
                        if (rectangle.Width > 0 && rectangle.Height > 0) graphics.FillRectangle(Brushes.Black, rectangle);
                    }
                }
                using (var image = new Bitmap(width, height, PixelFormat.Format24bppRgb))
                using (var graphics = Graphics.FromImage(image))
                using (var stream = new MemoryStream())
                {
                    graphics.InterpolationMode = InterpolationMode.HighQualityBicubic;
                    graphics.DrawImage(source, new Rectangle(0, 0, width, height));
                    image.Save(stream, ImageFormat.Png);
                    Contract.Require(stream.Length <= 10 * 1024 * 1024, "SCREENSHOT_LIMIT_EXCEEDED");
                    encoded = Convert.ToBase64String(stream.ToArray());
                }
            }
            window.Revalidate();
            state.Captured = DateTime.UtcNow;
            state.Picture = Contract.Object("data", encoded, "windowId", window.Handle.ToInt64(), "windowTitle", window.Title,
                "displayId", window.Monitor, "width", width, "height", height, "scale", scale, "dpi", window.Dpi,
                "originX", bounds.Left, "originY", bounds.Top, "captureMethod", "PrintWindow", "lines", new object[0]);
            return state.Picture;
        }

        private static void SafeTarget(Node node, Window window)
        {
            Contract.Require(node.Enabled && !node.Password && !sensitive.IsMatch(node.Label) && !sensitive.IsMatch(node.Identifier),
                "SENSITIVE_OR_DISABLED_TARGET_BLOCKED");
            Contract.Require(node.Bounds.Width > 0 && node.Bounds.Height > 0 && window.Bounds.Contains(node.Bounds), "TARGET_OUTSIDE_WINDOW");
        }

        private static void Hit(Window window, Node target, Point point)
        {
            Contract.Require(window.Bounds.Contains(point) && target.Bounds.Contains(point), "TARGET_POINT_MISMATCH");
            var hit = AutomationElement.FromPoint(new System.Windows.Point(point.X, point.Y));
            bool composite = new[] { "AXButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXComboBox", "AXTab", "AXMenuItem", "AXTextField" }.Contains(target.Role);
            for (int depth = 0; hit != null && depth < 20; depth++)
            {
                var current = hit.Current;
                Contract.Require(current.ProcessId == window.Pid && !current.IsPassword &&
                    !sensitive.IsMatch(current.Name ?? "") && !sensitive.IsMatch(current.AutomationId ?? ""), "TARGET_POINT_MISMATCH");
                if (Runtime(hit) == target.Runtime) return;
                Contract.Require(composite, "TARGET_POINT_MISMATCH");
                hit = TreeWalker.ControlViewWalker.GetParent(hit);
            }
            throw new Stop("TARGET_POINT_MISMATCH");
        }

        private static Point Center(Node node)
        {
            return new Point(node.Bounds.Left + node.Bounds.Width / 2, node.Bounds.Top + node.Bounds.Height / 2);
        }

        private static List<Native.Input> Keys(string value)
        {
            ushort key;
            bool control = false, shift = false, extended = false;
            switch (value)
            {
                case "Return": key = 13; break;
                case "Tab": key = 9; break;
                case "Escape": key = 27; break;
                case "Space": key = 32; break;
                case "Delete": key = 46; extended = true; break;
                case "Up": key = 38; extended = true; break;
                case "Down": key = 40; extended = true; break;
                case "Left": key = 37; extended = true; break;
                case "Right": key = 39; extended = true; break;
                case "PageDown": key = 34; extended = true; break;
                case "PageUp": key = 33; extended = true; break;
                case "Home": key = 36; extended = true; break;
                case "End": key = 35; extended = true; break;
                case "F12": key = 123; break;
                case "ctrl+l": key = 76; control = true; break;
                case "ctrl+f": key = 70; control = true; break;
                case "ctrl+shift+i": key = 73; control = true; shift = true; break;
                default: throw new Stop("KEY_UNSUPPORTED");
            }
            var inputs = new List<Native.Input>();
            if (control) inputs.Add(Native.Key(17, 0, 0));
            if (shift) inputs.Add(Native.Key(16, 0, 0));
            inputs.Add(Native.Key(key, 0, extended ? 1U : 0U));
            inputs.Add(Native.Key(key, 0, extended ? 3U : 2U));
            if (shift) inputs.Add(Native.Key(16, 0, 2));
            if (control) inputs.Add(Native.Key(17, 0, 2));
            return inputs;
        }

        private Dictionary<string, object> Launch(Dictionary<string, object> args)
        {
            Contract.Keys(args, "app", "action", "interactionMode", "restartExisting");
            Contract.Require(!args.ContainsKey("restartExisting") || Contract.Get(args, "restartExisting") is bool && !(bool)args["restartExisting"],
                "RESTART_UNSUPPORTED");
            string app = Contract.Text(args, "app", 255, false), path;
            Contract.Require(apps.TryGetValue(app, out path) && File.Exists(path), "APP_NOT_AUTHORIZED");
            uint last = Native.Idle();
            IntPtr previous = Native.GetForegroundWindow();
            var windows = Windows(app, 0, null);
            Contract.Require(windows.Count <= 1, "EXACT_WINDOW_REQUIRED");
            bool launched = false;
            if (windows.Count == 0)
            {
                // Launch only the configured executable. No shell, arguments, verb, URL, restart or elevation.
                using (var process = Process.Start(new ProcessStartInfo(path) { UseShellExecute = false, Arguments = "", WorkingDirectory = Path.GetDirectoryName(path) }))
                {
                    Contract.Require(process != null, "LAUNCH_FAILED");
                    launched = true;
                    var timer = Stopwatch.StartNew();
                    while (timer.ElapsedMilliseconds < 5000)
                    {
                        Contract.Require(Native.LastActivity() == last, "HUMAN_INPUT_INTERRUPTED");
                        windows = Windows(app, 0, null);
                        if (windows.Count > 0) break;
                        Thread.Sleep(100);
                    }
                }
            }
            Contract.Require(windows.Count == 1, "LAUNCH_WINDOW_UNAVAILABLE");
            var window = windows[0];
            Point target = new Point(window.Bounds.Left + window.Bounds.Width / 2, window.Bounds.Top + window.Bounds.Height / 2);
            using (var ghost = new Ghost(target, window.Bounds))
            {
                Native.Desktop(); Native.NoHeldInput();
                Contract.Require(Native.LastActivity() == last, "HUMAN_INPUT_INTERRUPTED");
                window.Revalidate();
                if (Native.GetForegroundWindow() != window.Handle)
                    Contract.Require(Native.SetForegroundWindow(window.Handle), "FOREGROUND_ACTIVATION_REFUSED");
                Contract.Require(Native.GetForegroundWindow() == window.Handle, "FOREGROUND_ACTIVATION_REFUSED");
            }
            lastVisual = null;
            return Contract.Object("verified", true, "action", "launch", "launched", launched,
                "interactionMode", "foreground", "inputChannel", "Win32", "foregroundChanged", previous != window.Handle,
                "foregroundActiveAfter", true, "frontmostUnchanged", previous == window.Handle,
                "verification", "Exact configured process and foreground window verified", "afterSnapshot", Observe(window).Data());
        }

        private Dictionary<string, object> Action(Dictionary<string, object> args)
        {
            Contract.Require(Contract.Text(args, "interactionMode", 30, false) == "foreground", "FOREGROUND_MODE_REQUIRED");
            string action = Contract.Text(args, "action", 30, false);
            if (action == "launch") return Launch(args);
            Contract.Keys(args, "app", "pid", "action", "selector", "precondition", "expected", "windowTitle", "interactionMode", "text", "context", "key");
            Contract.Require(new[] { "click", "type_text", "press_key" }.Contains(action), "ACTION_UNSUPPORTED");
            Contract.Text(args, "windowTitle", 200, false);
            var before = Observe(SelectWindow(args));
            var target = before.Unique(Contract.Map(Contract.Get(args, "selector")));
            SafeTarget(target, before.Window);
            var precondition = Contract.Map(Contract.Get(args, "precondition"));
            var expected = Contract.Map(Contract.Get(args, "expected"));
            Contract.Require(before.Assert(precondition), "PRECONDITION_FAILED");
            Contract.Require(!before.Assert(expected), "POSTCONDITION_ALREADY_SATISFIED");
            string text = "";
            List<Native.Input> inputs;
            Point point = Center(target);
            if (action == "click")
            {
                Contract.Require(!args.ContainsKey("text") && !args.ContainsKey("context") && !args.ContainsKey("key"), "REQUEST_INVALID");
                inputs = new List<Native.Input> { Native.Move(point), Native.Mouse(2, 0), Native.Mouse(4, 0) };
            }
            else if (action == "type_text")
            {
                Contract.Require(!args.ContainsKey("key"), "REQUEST_INVALID");
                text = Contract.Text(args, "text", 1000, false);
                if (args.ContainsKey("context")) Contract.Require(!sensitive.IsMatch(Contract.Text(args, "context", 100, true)), "SENSITIVE_TARGET_BLOCKED");
                Contract.Require(target.Role == "AXTextField" || target.Role == "AXTextArea", "TEXT_TARGET_REQUIRED");
                inputs = new List<Native.Input>();
                foreach (char unit in text) { inputs.Add(Native.Key(0, unit, 4)); inputs.Add(Native.Key(0, unit, 6)); }
            }
            else
            {
                Contract.Require(!args.ContainsKey("text") && !args.ContainsKey("context"), "REQUEST_INVALID");
                inputs = Keys(Contract.Text(args, "key", 30, false));
            }
            uint last = Native.Idle();
            Native.Guard(before.Window, last);
            using (var ghost = new Ghost(point, target.Bounds))
            {
                Native.Guard(before.Window, last);
                Hit(before.Window, target, point);
                if (action != "click")
                {
                    target.Element.SetFocus();
                    Native.Guard(before.Window, last);
                    Contract.Require(Runtime(AutomationElement.FocusedElement) == target.Runtime, "KEYBOARD_FOCUS_CHANGED");
                }
                // Re-evaluate state after the visible preview; input is never retried.
                var fresh = Observe(before.Window);
                Contract.Require(fresh.Unique(Contract.Map(args["selector"])).Runtime == target.Runtime &&
                    fresh.Assert(precondition) && !fresh.Assert(expected), "PRECONDITION_CHANGED");
                Native.Guard(before.Window, last);
                Hit(before.Window, target, point);
                if (action != "click") Contract.Require(Runtime(AutomationElement.FocusedElement) == target.Runtime, "KEYBOARD_FOCUS_CHANGED");
                Native.Emit(inputs);
            }
            lastVisual = null;
            Thread.Sleep(120);
            var after = Observe(before.Window);
            bool foreground = Native.GetForegroundWindow() == before.Window.Handle;
            bool verified = !after.Truncated && foreground && after.Assert(expected);
            return Contract.Object("verified", verified, "action", action, "control", target.Data(), "textLength", text.Length,
                "interactionMode", "foreground", "inputChannel", "SendInput", "frontmostUnchanged", foreground,
                "foregroundActiveAfter", foreground, "foregroundChanged", !foreground, "keyboardFocusVerified", action != "click",
                "verification", verified ? "Fresh UIA postcondition observed" : "Input dispatched; expected UIA postcondition not verified",
                "preconditionEvidence", precondition, "verificationEvidence", expected,
                "beforeSnapshot", before.Data(), "afterSnapshot", after.Data());
        }

        private Dictionary<string, object> VisualAction(Dictionary<string, object> args)
        {
            Contract.Keys(args, "app", "pid", "windowId", "windowTitle", "displayId", "width", "height", "scale", "action", "x", "y",
                "target_id", "target_role", "target_label", "direction", "amount", "end_x", "end_y", "end_target_id", "end_target_role", "end_target_label");
            var saved = lastVisual;
            lastVisual = null; // single use even when revalidation fails.
            Contract.Require(saved != null && saved.Picture != null && (DateTime.UtcNow - saved.Captured).TotalSeconds <= 12, "VISUAL_OBSERVATION_EXPIRED");
            string action = Contract.Text(args, "action", 30, false);
            Contract.Require(new[] { "move", "click", "double_click", "right_click", "scroll", "drag" }.Contains(action), "ACTION_UNSUPPORTED");
            var window = SelectWindow(args);
            Contract.Require(window.App == saved.Window.App && window.Pid == saved.Window.Pid && window.Handle == saved.Window.Handle &&
                window.Bounds == saved.Window.Bounds && window.Dpi == saved.Window.Dpi && window.Monitor == saved.Window.Monitor, "WINDOW_IDENTITY_CHANGED");
            foreach (string key in new[] { "windowId", "displayId", "width", "height" })
                Contract.Require(Contract.Integer(args, key, 1, Int64.MaxValue) == Convert.ToInt64(saved.Picture[key], CultureInfo.InvariantCulture), "VISUAL_GEOMETRY_CHANGED");
            Contract.Require(Contract.Text(args, "windowTitle", 200, false) == window.Title &&
                Math.Abs(Contract.Number(args, "scale") - Convert.ToDouble(saved.Picture["scale"], CultureInfo.InvariantCulture)) < 0.00000001, "VISUAL_GEOMETRY_CHANGED");
            var fresh = Observe(window);
            Contract.Require(!fresh.Truncated, "ACCESSIBILITY_TREE_INCOMPLETE");
            var target = VisualTarget(args, "target_", saved, fresh);
            Point point = VisualPoint(args, "", saved);
            SafeTarget(target, window);
            Node endTarget = null;
            Point end = point;
            if (action == "drag")
            {
                endTarget = VisualTarget(args, "end_target_", saved, fresh);
                SafeTarget(endTarget, window);
                end = VisualPoint(args, "end_", saved);
            }
            uint last = Native.Idle();
            Native.Guard(window, last);
            var inputs = new List<Native.Input> { Native.Move(point) };
            if (action == "click" || action == "double_click" || action == "right_click")
            {
                inputs.Add(Native.Mouse(action == "right_click" ? 8U : 2U, 0));
                inputs.Add(Native.Mouse(action == "right_click" ? 16U : 4U, 0));
                if (action == "double_click") { inputs.Add(Native.Mouse(2, 0)); inputs.Add(Native.Mouse(4, 0)); }
            }
            else if (action == "scroll")
            {
                string direction = Contract.Text(args, "direction", 8, false);
                Contract.Require(direction == "up" || direction == "down", "SCROLL_DIRECTION_UNSUPPORTED");
                int amount = (int)Contract.Integer(args, "amount", 1, 8) * 120;
                inputs.Add(Native.Mouse(0x800, unchecked((uint)(direction == "down" ? -amount : amount))));
            }
            else if (action == "drag")
            {
                inputs.Add(Native.Mouse(2, 0));
                for (int step = 1; step <= 12; step++)
                    inputs.Add(Native.Move(new Point(point.X + (end.X - point.X) * step / 12, point.Y + (end.Y - point.Y) * step / 12)));
                inputs.Add(Native.Mouse(4, 0));
            }
            using (var ghost = new Ghost(action == "drag" ? end : point, target.Bounds))
            {
                Native.Guard(window, last);
                Hit(window, target, point);
                if (endTarget != null) Hit(window, endTarget, end);
                Native.Emit(inputs);
            }
            Thread.Sleep(120);
            var after = Observe(window);
            var picture = Capture(after);
            return Contract.Object("action", Contract.Object("action", action, "inputChannel", "SendInput",
                    "foregroundActive", Native.GetForegroundWindow() == window.Handle, "verificationRequired", true),
                "target", target.Data(), "endTarget", endTarget == null ? null : endTarget.Data(),
                "state", after.Data(), "picture", picture, "verificationRequired", true,
                "before", Contract.Object("windowId", window.Handle.ToInt64(), "windowTitle", window.Title, "displayId", window.Monitor,
                    "width", saved.Picture["width"], "height", saved.Picture["height"], "scale", saved.Picture["scale"]));
        }

        private static Point VisualPoint(Dictionary<string, object> args, string prefix, Snapshot state)
        {
            return Contract.ScreenshotPoint((int)Contract.Integer(args, prefix + "x", 0, 3999),
                (int)Contract.Integer(args, prefix + "y", 0, 3999), (int)state.Picture["width"], (int)state.Picture["height"],
                (double)state.Picture["scale"], state.Window.Bounds.Left, state.Window.Bounds.Top);
        }

        private static Node VisualTarget(Dictionary<string, object> args, string prefix, Snapshot saved, Snapshot fresh)
        {
            int id = (int)Contract.Integer(args, prefix + "id", 1, 1500);
            string role = Contract.Text(args, prefix + "role", 100, false);
            string label = Contract.Text(args, prefix + "label", 200, true);
            var old = saved.Nodes.SingleOrDefault(n => n.Id == id);
            Contract.Require(old != null && old.Role == role && old.Label == label, "OBSERVED_TARGET_MISMATCH");
            var current = fresh.Nodes.SingleOrDefault(n => n.Runtime == old.Runtime);
            Contract.Require(current != null && current.Role == role && current.Label == label &&
                current.Identifier == old.Identifier && current.Bounds == old.Bounds, "TARGET_CHANGED");
            return current;
        }

        internal Dictionary<string, object> Run(string operation, Dictionary<string, object> args)
        {
            Native.Desktop();
            if (operation == "status")
            {
                Contract.Keys(args);
                string frontmost = "outside allowed apps";
                IntPtr front = Native.GetForegroundWindow();
                foreach (string app in apps.Keys)
                    if (Windows(app, 0, null).Any(w => w.Handle == front)) frontmost = app;
                bool blocked = false;
                try { Native.Idle(); } catch (Stop) { blocked = true; }
                return Contract.Object("platform", "windows", "accessibility", AutomationElement.RootElement != null, "screenRecording", null,
                    "frontmostApp", frontmost, "allowedApps", apps.Keys.ToArray(), "focusProtectionBlocked", blocked);
            }
            if (operation == "apps")
            {
                Contract.Keys(args);
                var result = new List<object>();
                foreach (string app in apps.Keys)
                    foreach (var window in Windows(app, 0, null))
                        result.Add(Contract.Object("bundleId", app, "name", app, "pid", window.Pid,
                            "frontmost", Native.GetForegroundWindow() == window.Handle, "allowed", true, "window", window.Metadata()));
                return Contract.Object("apps", result);
            }
            if (operation == "observe" || operation == "visual_observe")
            {
                Contract.Keys(args, "app", "pid", "windowTitle");
                if (operation == "visual_observe") Contract.Text(args, "windowTitle", 200, false);
                var state = Observe(SelectWindow(args));
                if (operation == "observe") return state.Data();
                Capture(state);
                lastVisual = state;
                return Contract.Object("state", state.Data(), "picture", state.Picture);
            }
            if (operation == "action") { lastVisual = null; return Action(args); }
            if (operation == "visual_action") return VisualAction(args);
            throw new Stop("OPERATION_UNSUPPORTED");
        }

        internal static void SelfTest()
        {
            Contract.Require(Marshal.SizeOf(typeof(Native.Input)) == 40 && Marshal.SizeOf(typeof(Native.LastInput)) == 8, "SELF_TEST_FAILED");
            Contract.Require(Contract.ScreenshotPoint(100, 50, 800, 600, 0.5, -1920, -200) == new Point(-1720, -100), "SELF_TEST_FAILED");
            Contract.Require(Contract.ScreenshotPoint(799, 599, 800, 600, 0.5, -1920, -200) == new Point(-322, 998), "SELF_TEST_FAILED");
            int rejected = 0;
            try { Contract.ScreenshotPoint(800, 0, 800, 600, 0.5, 0, 0); } catch (Stop) { rejected++; }
            try { Contract.ScreenshotPoint(0, 0, 800, 600, Double.NaN, 0, 0); } catch (Stop) { rejected++; }
            try { Contract.Keys(Contract.Object("shell", "ignored"), "app"); } catch (Stop) { rejected++; }
            try { Contract.Integer(Contract.Object("pid", true), "pid", 1, 99); } catch (Stop) { rejected++; }
            try { Keys("ctrl+alt+delete"); } catch (Stop) { rejected++; }
            try { Contract.Apps(Contract.Object("org.thozha.fixture", @"\\server\share\app.exe")); } catch (Stop) { rejected++; }
            try { Contract.Apps(Contract.Object("org.thozha.fixture", @"C:\safe\..\app.exe")); } catch (Stop) { rejected++; }
            try { Contract.Apps(Contract.Object("org.thozha.fixture", @"C:\safe\app.exe", "org.thozha.other", @"c:\SAFE\APP.exe")); } catch (Stop) { rejected++; }
            Contract.Require(Contract.Apps(Contract.Object("org.thozha.fixture", @"C:\Thozha\fixture.exe")).Count == 1 &&
                rejected == 8 && Keys("ctrl+l").Count == 4 && Keys("Return").Count == 2, "SELF_TEST_FAILED");
            var snapshot = new Snapshot { Nodes = new List<Node> { new Node {
                Id = 1, Role = "AXStaticText", Label = "State", Identifier = "state", Value = "Opening", Password = false } } };
            var check = Contract.Object("selector", Contract.Object("field", "identifier", "value", "state"), "valueContains", "Open");
            Contract.Require(!snapshot.Assert(check), "SELF_TEST_FAILED");
            snapshot.Nodes[0].Value = "Open";
            Contract.Require(snapshot.Assert(check), "SELF_TEST_FAILED");
            snapshot.Nodes[0].Password = true;
            Contract.Require(!snapshot.Assert(check), "SELF_TEST_FAILED");
            // No UIA calls, screen reads, overlay windows, mouse or keyboard in this mode.
        }
    }

    internal static class Program
    {
        private static readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 16 * 1024 * 1024, RecursionLimit = 32 };
        private static Process parent;

        private static string Line()
        {
            var text = new StringBuilder();
            int next;
            while ((next = Console.In.Read()) >= 0)
            {
                if (next == '\n') return text.ToString();
                Contract.Require(text.Length < 128 * 1024, "REQUEST_LIMIT_EXCEEDED");
                if (next != '\r') text.Append((char)next);
            }
            return text.Length == 0 ? null : text.ToString();
        }

        private static void Reply(object response)
        {
            Console.Out.WriteLine(json.Serialize(response));
            Console.Out.Flush();
        }

        [MTAThread]
        private static int Main(string[] arguments)
        {
            Console.InputEncoding = new UTF8Encoding(false);
            Console.OutputEncoding = new UTF8Encoding(false);
            if (arguments.Length == 1 && arguments[0] == "--self-test")
            {
                try { Controller.SelfTest(); Reply(Contract.Object("ok", true, "selfTest", "geometry_protocol_only")); return 0; }
                catch { Reply(Contract.Object("ok", false, "error", Contract.Object("code", "SELF_TEST_FAILED"))); return 1; }
            }
            Mutex owner = null;
            bool acquired = false;
            try
            {
                Contract.Require(arguments.Length == 0 && Environment.OSVersion.Platform == PlatformID.Win32NT, "NATIVE_WINDOWS_REQUIRED");
                string task = Environment.GetEnvironmentVariable("THOZHA_WINDOWS_TASK_ID") ?? "";
                Contract.Require(Regex.IsMatch(task, @"\A[0-9a-f]{32}\z"), "SUPERVISOR_TASK_REQUIRED");
                var apps = Contract.Apps(json.DeserializeObject(Environment.GetEnvironmentVariable("THOZHA_WINDOWS_CONTROL_APPS") ?? "{}"));
                Contract.Require(apps.Values.All(path => Native.GetDriveType(Path.GetPathRoot(path)) == 3), "LOCAL_FIXED_DRIVE_REQUIRED");
                Contract.Require(Native.SetProcessDpiAwarenessContext(new IntPtr(-4)) ||
                    Native.AreDpiAwarenessContextsEqual(Native.GetThreadDpiAwarenessContext(), new IntPtr(-4)), "PER_MONITOR_DPI_REQUIRED");
                Native.Desktop();
                Native.ProcessPath((uint)Process.GetCurrentProcess().Id); // refuse running this helper elevated.
                int parentPid;
                Contract.Require(Int32.TryParse(Environment.GetEnvironmentVariable("THOZHA_WINDOWS_PARENT_PID"), out parentPid) &&
                    parentPid > 0 && parentPid != Process.GetCurrentProcess().Id, "SUPERVISOR_PARENT_REQUIRED");
                Native.ProcessPath((uint)parentPid);
                parent = Process.GetProcessById(parentPid);
                parent.EnableRaisingEvents = true;
                parent.Exited += delegate { Environment.Exit(0); };
                Contract.Require(!parent.HasExited, "SUPERVISOR_PARENT_EXITED");
                using (var identity = WindowsIdentity.GetCurrent())
                {
                    Contract.Require(identity.User != null, "PROCESS_IDENTITY_UNAVAILABLE");
                    owner = new Mutex(false, @"Local\Thozha.DesktopInput." + identity.User.Value);
                }
                try { acquired = owner.WaitOne(0); }
                catch (AbandonedMutexException) { acquired = true; throw new Stop("DESKTOP_OWNER_RECOVERY_REQUIRED"); }
                Contract.Require(acquired, "DESKTOP_BUSY");
                var controller = new Controller(apps);
                string line;
                while ((line = Line()) != null)
                {
                    try
                    {
                        var request = Contract.Map(json.DeserializeObject(line));
                        Contract.Keys(request, "operation", "args", "task_id");
                        Contract.Require(Contract.Text(request, "task_id", 32, false) == task, "TASK_CONTEXT_MISMATCH");
                        var stopwatch = Stopwatch.StartNew();
                        var result = controller.Run(Contract.Text(request, "operation", 40, false), Contract.Map(Contract.Get(request, "args")));
                        result["elapsedMs"] = stopwatch.ElapsedMilliseconds;
                        Reply(Contract.Object("ok", true, "result", result));
                    }
                    catch (Stop failure) { Reply(Contract.Object("ok", false, "error", Contract.Object("code", failure.Message))); }
                    catch { Reply(Contract.Object("ok", false, "error", Contract.Object("code", "NATIVE_WINDOWS_REQUEST_FAILED"))); }
                }
                return 0;
            }
            catch (Stop failure) { Reply(Contract.Object("ok", false, "error", Contract.Object("code", failure.Message))); return 1; }
            catch { Reply(Contract.Object("ok", false, "error", Contract.Object("code", "NATIVE_WINDOWS_INITIALIZATION_FAILED"))); return 1; }
            finally
            {
                if (owner != null) { if (acquired) owner.ReleaseMutex(); owner.Dispose(); }
                if (parent != null) parent.Dispose();
            }
        }
    }
}
