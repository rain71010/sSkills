using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("Token 悬浮窗")]
[assembly: AssemblyProduct("Token 悬浮窗")]
[assembly: AssemblyDescription("本机 Codex Token 使用速度")]

internal static class Launcher
{
    [STAThread]
    private static int Main()
    {
        try
        {
            string folder = AppDomain.CurrentDomain.BaseDirectory;
            if (!File.Exists(Path.Combine(folder, "start.cmd")))
                throw new FileNotFoundException("请将启动器、start.cmd 和其他程序文件放在同一目录。");

            // The console and GUI entries share one interpreter and dependency check.
            var start = new ProcessStartInfo
            {
                FileName = Path.Combine(Environment.SystemDirectory, "cmd.exe"),
                Arguments = "/d /v:off /s /c \"\"%TOKEN_METER_START%\" --quiet\"",
                WorkingDirectory = folder,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            start.EnvironmentVariables["TOKEN_METER_START"] = Path.Combine(folder, "start.cmd");
            using (Process child = Process.Start(start))
            {
                if (child == null)
                    throw new InvalidOperationException("无法运行 start.cmd。");
                child.WaitForExit();
                if (child.ExitCode != 0)
                    throw new InvalidOperationException(
                        "启动失败。请双击同目录的 start.cmd 查看 Python 环境检查结果和安装命令。");
            }
            return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "Token 悬浮窗", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
