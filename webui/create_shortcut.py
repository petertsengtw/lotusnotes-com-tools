"""
在桌面建立「自動化工具」捷徑，雙擊即開啟工具網頁（sdd8.md）。
用法: venv32\\Scripts\\python.exe webui\\create_shortcut.py

換電腦或專案資料夾搬家後重跑一次即可（捷徑裡記的是絕對路徑）。
"""
import os

import win32com.client

WEBUI_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(WEBUI_DIR)
SHORTCUT_NAME = "自動化工具.lnk"


def main():
    shell = win32com.client.Dispatch("WScript.Shell")
    desktop = shell.SpecialFolders("Desktop")  # 桌面被 OneDrive 重新導向時也抓得到正確位置
    path = os.path.join(desktop, SHORTCUT_NAME)

    shortcut = shell.CreateShortcut(path)
    shortcut.TargetPath = os.path.join(ROOT, "venv32", "Scripts", "pythonw.exe")
    shortcut.Arguments = f'"{os.path.join(WEBUI_DIR, "launch.pyw")}"'
    shortcut.WorkingDirectory = ROOT
    shortcut.Description = "開啟工具網頁（特約商店、新聞稿等自動化工具）"
    shortcut.IconLocation = r"%SystemRoot%\System32\shell32.dll,21"
    shortcut.Save()
    print(f"已建立捷徑：{path}")


if __name__ == "__main__":
    main()
