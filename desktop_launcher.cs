using System;
using System.Diagnostics;
using System.IO;

internal static class DesktopLauncher
{
    private static int Main(string[] args)
    {
        Console.Title = "Video Finder";
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string python = Path.Combine(root, @".venv\Scripts\python.exe");
        try
        {
            if (!File.Exists(python))
                throw new FileNotFoundException("Video Finder requires its project Python environment. Run start.bat first.");
            string mode = args.Length == 1 && args[0] == "--no-browser" ? "--no-browser" : "--desktop";
            using (Process server = Process.Start(new ProcessStartInfo(
                python, "-X utf8 run_web.py " + mode) { WorkingDirectory = root, UseShellExecute = false }))
            {
                server.WaitForExit();
                return server.ExitCode;
            }
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error.Message);
            if (!Console.IsInputRedirected) Console.ReadLine();
            return 1;
        }
    }
}
