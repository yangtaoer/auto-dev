using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Windows.Forms;
using Microsoft.Win32;

namespace AutoDev.Publisher
{
    // Bundled hashes are baked in after the installer is signed. No script
    // execution, elevated process, machine-wide store or unattended trust mode.
    internal static class FirstInstall
    {
        const string Title = "AutoDev · 首次安装与证书管理";
        static readonly string Folder = AppDomain.CurrentDomain.BaseDirectory;
        static readonly string Setup = Path.Combine(Folder, Bundle.Installer);

        [STAThread]
        static int Main(string[] args)
        {
            bool checkOnly = args.Length == 1 && args[0] == "--check";
            if (args.Length != 0 && !checkOnly) return 1;
            try
            {
                using (var signer = X509Certificate.CreateFromSignedFile(Application.ExecutablePath))
                using (var cert = new X509Certificate2(signer.GetRawCertData()))
                {
                    if (Authenticode.Sha256(cert.RawData) != Bundle.Pin || cert.Subject != "CN=Theo Yang")
                        throw new InvalidDataException("首次安装工具的签名证书不匹配。");
                    if (checkOnly) return Install(cert, true, false);
                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                    bool present = HasUserCopy(cert);
                    var choice = Ask(cert, present);
                    // An "Install" click with an existing certificate never
                    // authorizes a fresh import, even if the store changed.
                    if (choice == DialogResult.OK) return Install(cert, false, !present);
                    if (choice == DialogResult.Retry && HasUserCopy(cert) &&
                        MessageBox.Show("仅从当前账户移除上方指纹对应的证书。使用它签名的程序可能不再受信任。继续吗？",
                            Title, MessageBoxButtons.YesNo, MessageBoxIcon.Question,
                            MessageBoxDefaultButton.Button2) == DialogResult.Yes)
                    {
                        RemoveUserCopy(cert);
                        MessageBox.Show("已移除当前账户中的证书，AutoDev 和个人数据保持不变。", Title);
                    }
                    return 0;
                }
            }
            catch (Exception e)
            {
                if (!checkOnly)
                    MessageBox.Show(e.Message + "\n\n操作已停止。请联系提供者核对安装包或咨询公司 IT。",
                        Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 1;
            }
        }

        static bool HasUserCopy(X509Certificate2 cert)
        {
            // Logical stores can also expose machine roots. Only offer removal
            // when the current user actually has this exact certificate.
            using (var key = Registry.CurrentUser.OpenSubKey(
                @"Software\Microsoft\SystemCertificates\Root\Certificates\" + cert.Thumbprint))
                return key != null;
        }

        static void RemoveUserCopy(X509Certificate2 cert)
        {
            if (!HasUserCopy(cert)) return;
            using (var store = new X509Store(StoreName.Root, StoreLocation.CurrentUser))
            {
                store.Open(OpenFlags.ReadWrite | OpenFlags.OpenExistingOnly);
                foreach (var item in store.Certificates.Find(X509FindType.FindByThumbprint, cert.Thumbprint, false))
                {
                    if (Authenticode.Sha256(item.RawData) == Bundle.Pin && !item.HasPrivateKey)
                    {
                        store.Remove(item);
                        break;
                    }
                }
            }
            if (HasUserCopy(cert)) throw new InvalidOperationException("未能移除证书。");
        }

        static int Install(X509Certificate2 cert, bool checkOnly, bool consented)
        {
            if (Authenticode.Sha256(File.ReadAllBytes(Path.Combine(Folder, "Theo-Yang.cer"))) != Bundle.Pin)
                throw new InvalidDataException("证书文件与工具中的指纹不符。");
            if (DateTime.Now < cert.NotBefore || DateTime.Now >= cert.NotAfter)
                throw new InvalidDataException("证书不在有效期内。请核对系统时间和安装包版本。");
            // Keep the checked file read-only through the shell hand-off.
            using (var file = File.Open(Setup, FileMode.Open, FileAccess.Read, FileShare.Read))
            using (var sha = SHA256.Create())
            {
                if (BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "") != Bundle.SetupHash)
                    throw new InvalidDataException("安装包损坏或与首次安装工具的版本不符。");
                bool toolTrusted = Authenticode.Verify(Application.ExecutablePath, Bundle.Pin);
                bool trusted = Authenticode.Verify(Setup, Bundle.Pin);
                if (toolTrusted != trusted)
                    throw new InvalidDataException("Windows 对工具和安装包的验证结果不一致。");
                if (checkOnly) return trusted ? 0 : 2;
                if (!trusted)
                {
                    if (!consented || HasUserCopy(cert))
                        throw new InvalidOperationException("当前账户的证书信任状态已变化或受策略限制。");
                    using (var store = new X509Store(StoreName.Root, StoreLocation.CurrentUser))
                    {
                        store.Open(OpenFlags.ReadWrite | OpenFlags.OpenExistingOnly);
                        store.Add(cert);
                    }
                    try
                    {
                        if (!Authenticode.Verify(Setup, Bundle.Pin))
                            throw new InvalidOperationException("Windows 未信任该签名，无法继续安装。");
                    }
                    catch
                    {
                        RemoveUserCopy(cert);
                        throw;
                    }
                }
                Process.Start(new ProcessStartInfo(Setup) { WorkingDirectory = Folder, UseShellExecute = true });
                return 0;
            }
        }

        static DialogResult Ask(X509Certificate2 cert, bool present)
        {
            using (var window = new Form())
            {
                window.Text = Title;
                window.Font = new Font("Microsoft YaHei UI", 10);
                window.StartPosition = FormStartPosition.CenterScreen;
                window.FormBorderStyle = FormBorderStyle.FixedDialog;
                window.MaximizeBox = window.MinimizeBox = false;
                window.AutoSize = true;
                window.AutoSizeMode = AutoSizeMode.GrowAndShrink;
                window.BackColor = Color.White;
                window.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                var layout = new TableLayoutPanel { AutoSize = true, ColumnCount = 1, Padding = new Padding(22) };
                window.Controls.Add(layout);
                layout.Controls.Add(new Label { AutoSize = true, Text = "AutoDev   /   Theo Yang",
                    ForeColor = Color.FromArgb(18, 90, 77), Font = new Font(window.Font.FontFamily, 15, FontStyle.Bold) });
                layout.Controls.Add(new Label { AutoSize = true, Margin = new Padding(3, 12, 3, 8),
                    Text = "个人自签名证书，有效期至 " + cert.NotAfter.ToString("yyyy-MM-dd") +
                    "。姓名未经第三方认证。\n请通过另一条可信渠道与提供者核对完整的 SHA-256 指纹。" });
                layout.Controls.Add(new TextBox { ReadOnly = true, Width = 565, Font = new Font("Consolas", 10),
                    Text = Bundle.Pin, AccessibleName = "证书 SHA-256 指纹", TabStop = false });
                layout.Controls.Add(new Label { AutoSize = true, Margin = new Padding(3, 12, 3, 8),
                    Text = present ? "当前账户已添加此证书。移除信任不会卸载 AutoDev。" :
                    "确认后会将此证书加入当前 Windows 账户的“受信任的根证书颁发机构”。\n该账户也可能信任用此证书签名的其他程序。公司电脑请先确认 IT 政策允许。" });
                var consent = new CheckBox { AutoSize = true, Text = "我已核对指纹，同意在当前账户信任此证书" };
                if (!present) layout.Controls.Add(consent);
                var row = new FlowLayoutPanel { AutoSize = true, Anchor = AnchorStyles.Right, Margin = new Padding(0, 16, 0, 0) };
                var start = new Button { AutoSize = true, Enabled = present, Text = present ? "安装 AutoDev" : "信任并安装",
                    Padding = new Padding(9, 4, 9, 4), DialogResult = DialogResult.OK };
                consent.CheckedChanged += delegate { start.Enabled = consent.Checked; };
                if (present) row.Controls.Add(new Button { AutoSize = true, Text = "移除信任",
                    Padding = start.Padding, DialogResult = DialogResult.Retry });
                var cancel = new Button { AutoSize = true, Text = "取消", Padding = start.Padding, DialogResult = DialogResult.Cancel };
                row.Controls.Add(cancel);
                row.Controls.Add(start);
                layout.Controls.Add(row);
                window.CancelButton = cancel;
                return window.ShowDialog();
            }
        }
    }
}
