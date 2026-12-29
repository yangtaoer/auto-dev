using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;

namespace AutoDev.Publisher
{
    // Shared by the packager and the interactive first-install tool. A pinned
    // signature with an untrusted root is only usable for preflight, never launch.
    public static class Authenticode
    {
        [StructLayout(LayoutKind.Sequential)]
        private struct FileInfo
        {
            public uint Size;
            public IntPtr Path, Handle, Subject;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct TrustData
        {
            public uint Size;
            public IntPtr Policy, Client;
            public uint UI, Revocation, Choice;
            public IntPtr File;
            public uint Action;
            public IntPtr State, Url;
            public uint Flags, Context;
            public IntPtr Settings;
        }

        [DllImport("wintrust.dll", ExactSpelling = true)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern int WinVerifyTrust(IntPtr window, ref Guid action, ref TrustData data);

        public static string Sha256(byte[] bytes)
        {
            using (var sha = SHA256.Create())
                return BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-", "");
        }

        public static bool Verify(string path, string certificateHash)
        {
            using (var cert = X509Certificate.CreateFromSignedFile(path))
            {
                if (Sha256(cert.GetRawCertData()) != certificateHash)
                    throw new InvalidDataException("签名证书与指定发布者不符。");
            }

            var policy = new Guid("00AAC56B-CD44-11D0-8CC2-00C04FC295EE");
            var file = new FileInfo { Size = (uint)Marshal.SizeOf(typeof(FileInfo)) };
            var data = new TrustData {
                Size = (uint)Marshal.SizeOf(typeof(TrustData)),
                UI = 2, Choice = 1 // WTD_UI_NONE, WTD_CHOICE_FILE
            };
            try
            {
                file.Path = Marshal.StringToCoTaskMemUni(path);
                data.File = Marshal.AllocHGlobal((int)file.Size);
                Marshal.StructureToPtr(file, data.File, false);
                int result = WinVerifyTrust(new IntPtr(-1), ref policy, ref data);
                if (result == 0) return true;
                if (result == unchecked((int)0x800B0109)) return false; // CERT_E_UNTRUSTEDROOT
                throw new InvalidDataException(String.Format("Windows 签名验证失败（0x{0:X8}）。", result));
            }
            finally
            {
                Marshal.FreeCoTaskMem(file.Path);
                Marshal.FreeHGlobal(data.File);
            }
        }
    }
}
