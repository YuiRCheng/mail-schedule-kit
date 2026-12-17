# -*- coding: utf-8 -*-
"""打包 MailSchedule.exe（PyInstaller onedir）。

用法（在仓库根目录）：
    python packaging\\build_exe.py
产物：packaging\\output\\MailSchedule\\MailSchedule.exe
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARCHIVE_NAME = sys.argv[1] if len(sys.argv) > 1 else "MailSchedule"
OUT = os.path.join(ROOT, "packaging", "output")
ENTRY = os.path.join(ROOT, "packaging", "entry.py")

HIDDEN = [
    "mailctl.config", "mailctl.ai_client", "mailctl.fetch_gmail", "mailctl.calmgr",
    "mailctl.calsync", "mailctl.report", "mailctl.pipeline", "mailctl.watcher",
    "mailctl.settings_ui", "mailctl.settings_page", "mailctl.app",
    "webview.platforms.edgechromium", "webview.platforms.winforms",
]


def main():
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--windowed",
        "--icon", os.path.join(ROOT, "mailctl", "assets", "app.ico"),
        "--name", ARCHIVE_NAME,
        "--onedir",
        "--distpath", OUT,
        "--workpath", os.path.join(ROOT, "build"),
        "--specpath", os.path.join(ROOT, "packaging"),
        "--paths", ROOT,
        "--collect-all", "webview",
        "--collect-all", "googleapiclient",
        "--collect-all", "google_auth_oauthlib",
        "--collect-submodules", "google",
        "--add-data", os.path.join(ROOT, "mailctl", "assets", "notify-mail.ps1")
                      + os.pathsep + os.path.join("mailctl", "assets"),
    ]
    for h in HIDDEN:
        cmd += ["--hidden-import", h]
    cmd.append(ENTRY)
    print(" ".join(cmd))
    rc = subprocess.call(cmd, cwd=ROOT)
    if rc == 0:
        print("OK ->", os.path.join(OUT, ARCHIVE_NAME, ARCHIVE_NAME + ".exe"))
    return rc


if __name__ == "__main__":
    sys.exit(main())
