#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build.py — 把 VideoDL 打包成單一免安裝執行檔

用法:
    pip install pyinstaller
    python build.py

產出:
    dist/VideoDL.exe   (Windows)
    dist/VideoDL       (macOS / Linux)

注意: PyInstaller 不能跨平台編譯。要 Windows 的 .exe 就得在 Windows 上跑。
      沒有 Windows 機器的話，用 .github/workflows/build.yml 讓 GitHub 代建。
"""

import shutil
import subprocess
import sys
from pathlib import Path

# Windows 的預設輸出編碼（cp950 / cp1252）印不出部分中文，
# 輸出被導向管線時尤其容易整支程式 crash。先強制轉成 UTF-8。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = Path(__file__).resolve().parent
ENTRY = HERE / "video_dl_gui.py"


def main() -> int:
    if not ENTRY.is_file():
        sys.exit(f"[錯誤] 找不到 {ENTRY}")

    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        sys.exit("[錯誤] 請先安裝: pip install pyinstaller")

    # 清掉舊的建置產物
    for d in ("build", "dist"):
        shutil.rmtree(HERE / d, ignore_errors=True)
    for spec in HERE.glob("*.spec"):
        spec.unlink()

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile",           # 打包成單一檔案
        "--windowed",          # 不要跳出黑色主控台視窗
        "--name", "VideoDL",
        "--clean",
        "--noconfirm",
        str(ENTRY),
    ]

    # 若資料夾內有 icon.ico / icon.icns 就一併使用
    for ico in ("icon.ico", "icon.icns"):
        p = HERE / ico
        if p.is_file():
            cmd += ["--icon", str(p)]
            break

    print("執行:", " ".join(cmd), "\n")
    rc = subprocess.call(cmd, cwd=HERE)
    if rc != 0:
        return rc

    out = HERE / "dist"
    print("\n===== 打包完成 =====")
    for f in sorted(out.iterdir()):
        print(f"  {f.name}  ({f.stat().st_size / 1024 / 1024:.1f} MB)")
    print("\n把 dist/ 裡的檔案給使用者，雙擊即可執行。")
    print("首次啟動會自動抓 yt-dlp 與 ffmpeg 到執行檔旁的 bin/ 資料夾。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
