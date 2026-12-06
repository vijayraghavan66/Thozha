// Disposable local UIA acceptance fixture. No network, files or subprocesses.
using System;
using System.Drawing;
using System.Windows.Forms;

namespace Thozha.WindowsFixture
{
    internal sealed class Fixture : Form
    {
        private int count;
        private readonly Label counter;

        internal Fixture()
        {
            Text = "Thozha Windows Control Fixture";
            Name = "ThozhaWindowsControlFixture";
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(620, 380);
            var heading = new Label {
                Text = "Disposable native computer-use acceptance fixture",
                Location = new Point(24, 20), AutoSize = true
            };
            counter = new Label {
                Name = "counter-value", AccessibleName = "Counter: 0", Text = "Counter: 0",
                Location = new Point(24, 65), AutoSize = true
            };
            var increment = new Button {
                Name = "increment", AccessibleName = "Increment counter", Text = "Increment counter",
                Location = new Point(24, 100), Size = new Size(190, 38)
            };
            increment.Click += delegate {
                count++;
                counter.Text = "Counter: " + count;
                counter.AccessibleName = counter.Text;
            };
            var inputLabel = new Label {
                Text = "Ordinary text input", Location = new Point(24, 160), AutoSize = true
            };
            var input = new TextBox {
                Name = "fixture-text", AccessibleName = "Fixture text", Location = new Point(24, 185), Width = 360
            };
            var secureLabel = new Label {
                Text = "Blocked credential field (do not enter anything)",
                Location = new Point(24, 235), AutoSize = true
            };
            var secure = new TextBox {
                Name = "password-fixture", AccessibleName = "Password fixture", UseSystemPasswordChar = true,
                Location = new Point(24, 260), Width = 360
            };
            var hint = new Label {
                Text = "Move this window between monitors to check DPI and negative screen origins.",
                Location = new Point(24, 320), AutoSize = true
            };
            Controls.AddRange(new Control[] { heading, counter, increment, inputLabel, input, secureLabel, secure, hint });
        }

        [STAThread]
        private static void Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new Fixture());
        }
    }
}
