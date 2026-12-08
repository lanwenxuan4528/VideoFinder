"""Open the local UI in a browser-managed standalone window."""
import os
from pathlib import Path
import shutil
import subprocess
import webbrowser
import winreg


def open_window(url):
    for name, relative in (
        ("msedge.exe", "Microsoft/Edge/Application/msedge.exe"),
        ("chrome.exe", "Google/Chrome/Application/chrome.exe"),
    ):
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}") as key:
                    candidate = Path(winreg.QueryValueEx(key, "")[0].strip('"'))
                if launch(candidate, url):
                    return
            except OSError:
                pass
        for variable in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
            root = os.environ.get(variable)
            if root and launch(Path(root) / relative, url):
                return
        resolved = shutil.which(name)
        if resolved and launch(Path(resolved), url):
            return
    print("未找到 Edge 或 Chrome 应用窗口，尝试使用默认浏览器。", flush=True)
    if not webbrowser.open(url):
        print(f"无法自动打开，请打开 {url}", flush=True)


def launch(executable, url):
    if not executable.is_file():
        return False
    try:
        subprocess.Popen([str(executable), f"--app={url}"])
    except OSError:
        return False
    return True
