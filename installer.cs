using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Windows.Forms;

internal static class VideoFinderSetup
{
    [STAThread]
    private static int Main(string[] args)
    {
        bool verify = args.Length == 2 && args[0] == "--verify-install";
        string baseDir = verify ? Path.GetFullPath(args[1]) :
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VideoFinder", "Apps");
        string target = Path.Combine(baseDir, "0.2.0-preview");
        string launcher = Path.Combine(target, "VideoFinder.exe");
        string staging = Path.Combine(baseDir, ".setup-" + Guid.NewGuid().ToString("N"));
        try
        {
            if (!File.Exists(launcher))
            {
                if (!verify && MessageBox.Show("安装 VideoFinder 到当前 Windows 用户目录？",
                        "VideoFinder 安装", MessageBoxButtons.OKCancel) != DialogResult.OK)
                    return 0;

                using (FileStream installer = File.OpenRead(Assembly.GetExecutingAssembly().Location))
                using (BinaryReader reader = new BinaryReader(installer))
                {
                    installer.Seek(-16, SeekOrigin.End);
                    long size = reader.ReadInt64();
                    if (reader.ReadInt64() != 0x5646494E44455232 || size <= 0 || size > installer.Length - 16)
                        throw new InvalidDataException("安装包不完整，请重新下载。");

                    Directory.CreateDirectory(staging);
                    string archive = Path.Combine(staging, "payload.zip");
                    installer.Position = installer.Length - 16 - size;
                    byte[] bytes = new byte[1024 * 1024];
                    using (FileStream output = File.Create(archive))
                    {
                        while (size > 0)
                        {
                            int count = installer.Read(bytes, 0, (int)Math.Min(size, bytes.Length));
                            if (count == 0) throw new EndOfStreamException();
                            output.Write(bytes, 0, count);
                            size -= count;
                        }
                    }
                    string tar = Path.Combine(Environment.SystemDirectory, "tar.exe");
                    using (Process extractor = Process.Start(new ProcessStartInfo(tar, "-xf payload.zip")
                    {
                        WorkingDirectory = staging, UseShellExecute = false, CreateNoWindow = true,
                    }))
                    {
                        extractor.WaitForExit();
                        if (extractor.ExitCode != 0) throw new InvalidDataException("无法解压安装包。");
                    }
                    string application = Path.Combine(staging, "VideoFinder");
                    if (!File.Exists(Path.Combine(application, "VideoFinder.exe")))
                        throw new InvalidDataException("安装包里找不到 VideoFinder.exe。");
                    Directory.Move(application, target);
                }
            }
            if (!verify)
                Process.Start(new ProcessStartInfo(launcher) { WorkingDirectory = target });
            return 0;
        }
        catch (Exception error)
        {
            if (verify) File.WriteAllText(Path.Combine(baseDir, "verify-error.txt"), error.ToString());
            else MessageBox.Show(error.Message, "VideoFinder 安装失败");
            return 1;
        }
        finally
        {
            if (Directory.Exists(staging))
            {
                try { Directory.Delete(staging, true); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }
    }
}
