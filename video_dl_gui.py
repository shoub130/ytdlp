#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VideoDL — 影片下載 / 轉檔工具（GUI 版）

貼上網址 → 選格式 → 按下載。

  * 只用 Python 內建 tkinter，不需要 pip install
  * 首次下載時自動取得 yt-dlp 與 ffmpeg 到執行檔旁的 bin/
  * 可用 PyInstaller 打包成單一免安裝執行檔
  * 自動偵測 yt-dlp 過舊並更新（YouTube 403 的主因）

執行:
    python video_dl_gui.py            # 開啟視窗
    python video_dl_gui.py --check    # 不開視窗，只檢查狀態（打包後驗證用）
    python video_dl_gui.py --update   # 不開視窗，只更新 yt-dlp
"""

import datetime as _dt
import os
import queue
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.request
import zipfile
from pathlib import Path

APP_NAME = "VideoDL"
APP_VER = "1.2"

# yt-dlp 超過這個天數就提醒更新（YouTube 大約每數週會改一次規則）
STALE_DAYS = 21


# =====================================================================
# 執行檔位置管理
# =====================================================================

def app_dir() -> Path:
    """程式所在資料夾。打包後指向執行檔旁邊（而非 PyInstaller 暫存目錄），
    這樣抓下來的 bin/ 才能在下次啟動時重複使用。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


BIN_DIR = app_dir() / "bin"


def _plat() -> str:
    if sys.platform.startswith("win"):
        return "win"
    if sys.platform == "darwin":
        return "mac"
    return "linux"


YTDLP_URLS = {
    "win": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe",
    "mac": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_macos",
    "linux": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_linux",
}

FFMPEG_URLS = {
    "win": "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/"
           "ffmpeg-master-latest-win64-gpl.zip",
    "linux": "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/"
             "ffmpeg-master-latest-linux64-gpl.tar.xz",
    # macOS 無官方 static build，改為引導使用者用 brew 安裝
}

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform.startswith("win") else 0


def _exe(name: str) -> str:
    return name + ".exe" if _plat() == "win" else name


def find_ytdlp():
    local = BIN_DIR / _exe("yt-dlp")
    if local.is_file():
        return local
    found = shutil.which("yt-dlp")
    return Path(found) if found else None


def find_ffmpeg():
    local = BIN_DIR / _exe("ffmpeg")
    if local.is_file():
        return local
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def _download(url: str, dest: Path, log, prog=None) -> None:
    """下載檔案。prog(percent, text) 會被頻繁呼叫以更新 UI 進度條。"""
    import time

    name = url.rsplit("/", 1)[-1]
    log(f"  下載 {name} ...")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VER}"})
    with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        mb_total = total / 1048576
        done = 0
        t0 = last_ui = time.monotonic()
        last_log = -1

        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)

            now = time.monotonic()
            # 每 0.3 秒更新一次 UI，讓使用者看得到它在動
            if prog and now - last_ui >= 0.3:
                last_ui = now
                mb = done / 1048576
                spd = mb / max(now - t0, 0.001)
                if total:
                    pct = done * 100 / total
                    eta = (total - done) / 1048576 / max(spd, 0.001)
                    prog(pct, f"取得 {name}　{mb:.1f}/{mb_total:.1f} MB"
                              f"　{spd:.1f} MB/s　剩餘約 {int(eta)} 秒")
                else:
                    prog(None, f"取得 {name}　已下載 {mb:.1f} MB　{spd:.1f} MB/s")

            if total:
                pct_i = done * 100 // total
                if pct_i != last_log and pct_i % 25 == 0:
                    log(f"    {pct_i}%  ({done / 1048576:.0f} MB)")
                    last_log = pct_i

    tmp.replace(dest)
    log(f"    完成（{dest.stat().st_size / 1048576:.0f} MB）")


def _extract_ffmpeg(pkg: Path, log, prog=None) -> None:
    """從壓縮檔中只取出 ffmpeg / ffprobe 兩支執行檔。"""
    wanted = {_exe("ffmpeg"), _exe("ffprobe")}

    def emit(name: str, data) -> None:
        base = Path(name).name
        out = BIN_DIR / base
        if prog:
            prog(None, f"解壓縮 {base}（檔案較大，請稍候）...")
        log(f"    解壓縮 {base} ...")
        with open(out, "wb") as f:
            shutil.copyfileobj(data, f, length=1048576)
        if _plat() != "win":
            out.chmod(0o755)
        log(f"    完成 {base}（{out.stat().st_size / 1048576:.0f} MB）")

    if pkg.suffix == ".zip":
        with zipfile.ZipFile(pkg) as z:
            for n in z.namelist():
                if Path(n).name in wanted:
                    with z.open(n) as src:
                        emit(n, src)
    else:
        with tarfile.open(pkg) as t:
            for m in t.getmembers():
                if m.isfile() and Path(m.name).name in wanted:
                    src = t.extractfile(m)
                    if src:
                        emit(m.name, src)


def ensure_tools(log, prog=None):
    """確保 yt-dlp 與 ffmpeg 存在，必要時自動下載。回傳 (ytdlp, ffmpeg)。"""
    plat = _plat()
    BIN_DIR.mkdir(parents=True, exist_ok=True)

    ytdlp = find_ytdlp()
    if not ytdlp:
        log("[初始化] 找不到 yt-dlp，正在自動取得（約 40MB）...")
        target = BIN_DIR / _exe("yt-dlp")
        _download(YTDLP_URLS[plat], target, log, prog)
        if plat != "win":
            target.chmod(0o755)
        ytdlp = target
        log("[初始化] yt-dlp 就緒。")

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        if plat == "mac":
            log("[初始化] 找不到 ffmpeg。macOS 請先執行: brew install ffmpeg")
            return ytdlp, None

        url = FFMPEG_URLS[plat]
        pkg = BIN_DIR / url.rsplit("/", 1)[-1]

        # 上次中斷留下的殘檔會導致誤判，先清掉重來
        stale = pkg.with_suffix(pkg.suffix + ".part")
        if stale.is_file():
            log(f"[初始化] 發現上次未完成的下載"
                f"（{stale.stat().st_size / 1048576:.0f} MB），重新開始。")
            stale.unlink(missing_ok=True)

        log("[初始化] 找不到 ffmpeg，正在自動取得（約 130MB，只需一次）...")
        log("          網路較慢時可能要 2~5 分鐘，進度條會顯示目前速度。")
        _download(url, pkg, log, prog)

        if prog:
            prog(None, "解壓縮中（檔案較大，約需 30~60 秒）...")
        log("  解壓縮中...")
        _extract_ffmpeg(pkg, log, prog)
        pkg.unlink(missing_ok=True)

        ffmpeg = find_ffmpeg()
        if ffmpeg:
            log("[初始化] ffmpeg 就緒。")

    return ytdlp, ffmpeg


# =====================================================================
# yt-dlp 版本與更新
# =====================================================================
# YouTube 會定期更換影片網址的簽章機制，yt-dlp 必須跟著更新。
# 過舊的 yt-dlp 典型症狀就是「解析成功但下載時 HTTP 403 Forbidden」。

VER_RE = re.compile(r"(\d{4})\.(\d{2})\.(\d{2})")


def ytdlp_version(ytdlp: Path):
    """回傳 (版本字串, 幾天前發布)；取不到則回傳 (None, None)。"""
    try:
        out = subprocess.run(
            [str(ytdlp), "--version"], capture_output=True, text=True,
            timeout=20, creationflags=NO_WINDOW,
        ).stdout.strip()
    except Exception:
        return None, None

    m = VER_RE.search(out)
    if not m:
        return (out or None), None
    try:
        d = _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return out, None
    return out, (_dt.date.today() - d).days


def update_ytdlp(ytdlp: Path, log, prog=None):
    """更新 yt-dlp。回傳 (是否成功, 新的執行檔路徑)。

    先試內建的 -U 自我更新；失敗時若該檔案在 bin/ 底下，改為直接重新下載。
    """
    old_ver, _ = ytdlp_version(ytdlp)
    log(f"[更新] 目前版本: {old_ver or '未知'}")
    if prog:
        prog(None, "正在更新 yt-dlp...")

    # ---- 方法 1: yt-dlp 內建自我更新 ----
    try:
        log("[更新] 嘗試內建自我更新 (-U) ...")
        r = subprocess.run(
            [str(ytdlp), "-U"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180,
            creationflags=NO_WINDOW,
        )
        for line in (r.stdout or "").splitlines():
            if line.strip():
                log("    " + line.strip())
        if r.returncode == 0:
            new_ver, _ = ytdlp_version(ytdlp)
            if new_ver and new_ver != old_ver:
                log(f"[更新] 完成: {old_ver} → {new_ver}")
            else:
                log(f"[更新] 已是最新版本（{new_ver or old_ver or '未知'}）。")
            return True, ytdlp
        log("[更新] 自我更新未成功，改用重新下載。")
    except subprocess.TimeoutExpired:
        log("[更新] 自我更新逾時，改用重新下載。")
    except Exception as e:
        log(f"[更新] 自我更新失敗（{e}），改用重新下載。")

    # ---- 方法 2: 直接重新下載（只適用於 bin/ 裡的版本）----
    try:
        in_bin = ytdlp.resolve().parent == BIN_DIR.resolve()
    except Exception:
        in_bin = False

    if not in_bin:
        log("[更新] 這支 yt-dlp 不在 bin/ 底下（可能是用 pip 安裝的），")
        log("        請改用:  pip install -U yt-dlp")
        return False, ytdlp

    try:
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        target = BIN_DIR / _exe("yt-dlp")
        log("[更新] 重新下載最新版 yt-dlp ...")
        _download(YTDLP_URLS[_plat()], target, log, prog)
        if _plat() != "win":
            target.chmod(0o755)
        new_ver, _ = ytdlp_version(target)
        log(f"[更新] 完成: {old_ver or '未知'} → {new_ver or '未知'}")
        return True, target
    except Exception as e:
        log(f"[更新] 重新下載失敗: {e}")
        log("        可手動下載後放進 bin/ ：")
        log(f"        {YTDLP_URLS[_plat()]}")
        return False, ytdlp


# =====================================================================
# 輸出格式定義 —— 介面上的下拉選單直接讀這張表
# =====================================================================
# mode:   "video" 走影片流程、"audio" 走純音訊流程
# recode: True = 真的重新編碼（慢）、False = 只換容器（快且無損）

FORMATS = {
    "MP4（推薦・最快）": {
        "mode": "video", "container": "mp4", "recode": False,
        "hint": "優先挑已經是 mp4 的串流，只做容器合併。畫質無損，數秒完成。",
    },
    "MP4（強制轉檔・相容性最高）": {
        "mode": "video", "container": "mp4", "recode": True,
        "hint": "重新編碼成 H.264。舊播放器或剪輯軟體吃不下時才需要，速度慢很多。",
    },
    "MKV（保留最高畫質）": {
        "mode": "video", "container": "mkv", "recode": False,
        "hint": "容器限制最少，可直接收容 VP9 / AV1 且不重新編碼。",
    },
    "MP3（只要音訊）": {
        "mode": "audio", "codec": "mp3", "quality": "192",
        "hint": "抽出音軌並轉成 192kbps MP3。",
    },
    "M4A（只要音訊・無損抽取）": {
        "mode": "audio", "codec": "m4a", "quality": "0",
        "hint": "多數網站音軌原本就是 m4a，可直接抽出不重新編碼。",
    },
}

DEFAULT_FORMAT = "MP4（推薦・最快）"
QUALITIES = ["最佳畫質", "2160p", "1440p", "1080p", "720p", "480p"]


def build_format_selector(quality: str, mode: str, container: str = "mp4") -> str:
    """組出 yt-dlp 的 -f 參數。"""
    if mode == "audio":
        return "bestaudio/best"

    # 挑 mp4 時優先選本來就是 mp4+m4a 的串流，合併時就不必重新編碼
    pref, apref = ("[ext=mp4]", "[ext=m4a]") if container == "mp4" else ("", "")

    if quality == "最佳畫質":
        return f"bv*{pref}+ba{apref}/bv*+ba/b"

    h = quality.rstrip("p")
    return (f"bv*{pref}[height<={h}]+ba{apref}/"
            f"bv*[height<={h}]+ba/b[height<={h}]/b")


# =====================================================================
# 下載邏輯（背景執行緒）
# =====================================================================

PROG_RE = re.compile(r"^PROG\|([^|]*)\|([^|]*)\|([^|]*)")
# 「解析成功但下載被擋」= yt-dlp 過舊的典型訊號
FORBIDDEN_RE = re.compile(r"HTTP Error 40[13]|Forbidden|nsig extraction failed",
                          re.IGNORECASE)


class Downloader(threading.Thread):
    def __init__(self, urls, opts, q: queue.Queue):
        super().__init__(daemon=True)
        self.urls, self.opts, self.q = urls, opts, q
        self.proc = None
        self.cancelled = False
        self.saw_forbidden = False   # 本支影片是否出現 403
        self.did_update = False      # 本次執行是否已經更新過（只自動更新一次）

    def log(self, msg: str) -> None:
        self.q.put(("log", msg))

    def run(self) -> None:
        def boot_prog(pct, text):
            self.q.put(("boot", (pct, text)))

        try:
            self.q.put(("stage", "檢查所需工具..."))
            ytdlp, ffmpeg = ensure_tools(self.log, boot_prog)
        except Exception as e:
            self.log(f"[錯誤] 工具準備失敗: {e}")
            self.log("       可改用手動安裝：見 MANUAL_FFMPEG.md。")
            self.q.put(("done", (0, len(self.urls))))
            return

        if not ytdlp:
            self.log("[錯誤] 無法取得 yt-dlp。")
            self.q.put(("done", (0, len(self.urls))))
            return
        if not ffmpeg:
            self.log("[錯誤] 缺少 ffmpeg，無法合併影音軌或轉檔。")
            self.q.put(("done", (0, len(self.urls))))
            return

        # 開工前先看一眼 yt-dlp 的新舊
        ver, age = ytdlp_version(ytdlp)
        if ver:
            self.log(f"[資訊] yt-dlp 版本 {ver}"
                     + (f"（{age} 天前發布）" if age is not None else ""))
        if age is not None and age > STALE_DAYS:
            self.log(f"[資訊] 版本已超過 {STALE_DAYS} 天，先更新以避免下載被擋。")
            ok, ytdlp = update_ytdlp(ytdlp, self.log, boot_prog)
            self.did_update = True

        ok_n = fail_n = 0
        for i, url in enumerate(self.urls, 1):
            if self.cancelled:
                break
            self.q.put(("stage", f"[{i}/{len(self.urls)}] 處理中..."))
            self.log(f"\n[{i}/{len(self.urls)}] {url}")
            try:
                rc = self._one(url, ytdlp, ffmpeg)

                # 403 且還沒更新過 → 自動更新後重試這一支
                if (rc != 0 and self.saw_forbidden and not self.did_update
                        and not self.cancelled):
                    self.log("  偵測到 403（通常代表 yt-dlp 過舊），自動更新後重試...")
                    upd_ok, ytdlp = update_ytdlp(ytdlp, self.log, boot_prog)
                    self.did_update = True
                    if upd_ok:
                        self.q.put(("stage", f"[{i}/{len(self.urls)}] 更新後重試..."))
                        self.log("  重試中...")
                        rc = self._one(url, ytdlp, ffmpeg)

                if self.cancelled:
                    self.log("  已取消")
                elif rc == 0:
                    ok_n += 1
                    self.log("  ✓ 完成")
                else:
                    fail_n += 1
                    self.log(f"  ✗ 失敗（yt-dlp 回傳碼 {rc}）")
                    if self.saw_forbidden:
                        self.log("    403 在更新後仍然出現，請試著把「登入 Cookie」")
                        self.log("    改成你平常看影片用的瀏覽器再跑一次。")
            except Exception as e:
                fail_n += 1
                self.log(f"  ✗ 失敗: {e}")

        self.q.put(("done", (ok_n, fail_n)))

    def _build_cmd(self, url, ytdlp: Path, ffmpeg: Path):
        o = self.opts
        spec = FORMATS[o["format"]]
        tmpl = ("PROG|%(progress._percent_str)s|%(progress._speed_str)s"
                "|%(progress._eta_str)s")

        cmd = [
            str(ytdlp), "--newline", "--no-warnings", "--ignore-errors",
            "--ffmpeg-location", str(ffmpeg.parent),
            "--progress-template", tmpl,
            "--retries", "5", "--fragment-retries", "5", "-N", "4",
            "-o", str(Path(o["outdir"]) / "%(title).150B [%(id)s].%(ext)s"),
        ]

        if spec["mode"] == "audio":
            cmd += ["-f", build_format_selector("", "audio"),
                    "-x", "--audio-format", spec["codec"],
                    "--audio-quality", spec["quality"]]
        else:
            cont = spec["container"]
            cmd += ["-f", build_format_selector(o["quality"], "video", cont),
                    "--merge-output-format", cont]
            if spec["recode"]:
                cmd += ["--recode-video", cont]
            if o["subs"]:
                cmd += ["--write-subs", "--write-auto-subs",
                        "--sub-langs", "zh-TW,zh-Hant,zh,en", "--embed-subs"]

        if o["cookies"] != "不使用":
            cmd += ["--cookies-from-browser", o["cookies"]]

        cmd.append(url)
        return cmd

    def _one(self, url: str, ytdlp: Path, ffmpeg: Path) -> int:
        self.saw_forbidden = False
        cmd = self._build_cmd(url, ytdlp, ffmpeg)

        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=NO_WINDOW,
        )

        for line in self.proc.stdout:
            line = line.rstrip()
            m = PROG_RE.match(line)
            if m:
                pct, spd, eta = (s.strip() for s in m.groups())
                self.q.put(("prog", (pct, f"{pct}   {spd}   剩餘 {eta}")))
            elif line.startswith("[Merger]"):
                self.q.put(("stage", "合併影音軌中..."))
                self.log("  合併影音軌中...")
            elif line.startswith(("[VideoConvertor]", "[ExtractAudio]")):
                self.q.put(("stage", "轉檔中（重新編碼，可能較久）..."))
                self.log("  轉檔中...")
            elif line.startswith("ERROR"):
                self.log("  " + line)
                if FORBIDDEN_RE.search(line):
                    self.saw_forbidden = True

        return self.proc.wait()

    def cancel(self) -> None:
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


class UpdaterThread(threading.Thread):
    """使用者按下「更新 yt-dlp」時跑的執行緒。"""

    def __init__(self, q: queue.Queue):
        super().__init__(daemon=True)
        self.q = q

    def log(self, msg: str) -> None:
        self.q.put(("log", msg))

    def run(self) -> None:
        def prog(pct, text):
            self.q.put(("boot", (pct, text)))

        try:
            ytdlp = find_ytdlp()
            if not ytdlp:
                self.log("[更新] 還沒有 yt-dlp，正在取得最新版...")
                BIN_DIR.mkdir(parents=True, exist_ok=True)
                target = BIN_DIR / _exe("yt-dlp")
                _download(YTDLP_URLS[_plat()], target, self.log, prog)
                if _plat() != "win":
                    target.chmod(0o755)
                self.log("[更新] 完成。")
            else:
                update_ytdlp(ytdlp, self.log, prog)
        except Exception as e:
            self.log(f"[更新] 失敗: {e}")
        self.q.put(("upd_done", None))


class VersionCheckThread(threading.Thread):
    """啟動時在背景看一眼版本，不擋住視窗。"""

    def __init__(self, q: queue.Queue):
        super().__init__(daemon=True)
        self.q = q

    def run(self) -> None:
        ytdlp = find_ytdlp()
        if not ytdlp:
            return
        ver, age = ytdlp_version(ytdlp)
        if not ver:
            return
        msg = f"yt-dlp 版本 {ver}"
        if age is not None:
            msg += f"（{age} 天前發布）"
        self.q.put(("log", "[資訊] " + msg))
        if age is not None and age > STALE_DAYS:
            self.q.put(("log", f"[提醒] 版本已超過 {STALE_DAYS} 天，"
                               f"建議按「更新 yt-dlp」。"))
            self.q.put(("log", "       下載時出現 403 Forbidden 多半就是這個原因，"))
            self.q.put(("log", "       程式也會在遇到 403 時自動更新並重試一次。"))


# =====================================================================
# GUI
# =====================================================================

def launch_gui() -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title(f"{APP_NAME} {APP_VER} — 影片下載 / 轉檔")
            self.geometry("820x680")
            self.minsize(720, 620)
            self.q = queue.Queue()
            self.worker = None
            self.updater = None
            self._build()
            self.after(100, self._pump)
            VersionCheckThread(self.q).start()

        def _build(self):
            pad = dict(padx=12, pady=6)

            # ---- 1. 網址 ----
            f1 = ttk.LabelFrame(self, text="1. 貼上影片網址（一行一個，可貼多筆）")
            f1.pack(fill="x", **pad)
            self.txt_urls = tk.Text(f1, height=5, wrap="none", undo=True)
            self.txt_urls.pack(fill="x", padx=8, pady=8)

            # ---- 2. 格式 ----
            f2 = ttk.LabelFrame(self, text="2. 選擇輸出格式")
            f2.pack(fill="x", **pad)
            r = ttk.Frame(f2)
            r.pack(fill="x", padx=8, pady=(8, 2))
            ttk.Label(r, text="格式").pack(side="left")
            self.var_fmt = tk.StringVar(value=DEFAULT_FORMAT)
            cb = ttk.Combobox(r, textvariable=self.var_fmt, width=28,
                              state="readonly", values=list(FORMATS.keys()))
            cb.pack(side="left", padx=(6, 20))
            cb.bind("<<ComboboxSelected>>", self._on_fmt)

            ttk.Label(r, text="畫質上限").pack(side="left")
            self.var_q = tk.StringVar(value="1080p")
            self.cb_q = ttk.Combobox(r, textvariable=self.var_q, width=11,
                                     state="readonly", values=QUALITIES)
            self.cb_q.pack(side="left", padx=6)

            self.var_hint = tk.StringVar()
            ttk.Label(f2, textvariable=self.var_hint, foreground="#666",
                      wraplength=770, justify="left").pack(
                anchor="w", padx=10, pady=(2, 8))

            # ---- 3. 儲存位置 ----
            f3 = ttk.LabelFrame(self, text="3. 儲存位置與其他選項")
            f3.pack(fill="x", **pad)
            r2 = ttk.Frame(f3)
            r2.pack(fill="x", padx=8, pady=(8, 4))
            ttk.Label(r2, text="資料夾").pack(side="left")
            self.var_out = tk.StringVar(
                value=str(Path.home() / "Downloads" / APP_NAME))
            ttk.Entry(r2, textvariable=self.var_out).pack(
                side="left", fill="x", expand=True, padx=8)
            ttk.Button(r2, text="瀏覽...", command=self._pick).pack(side="left")

            r3 = ttk.Frame(f3)
            r3.pack(fill="x", padx=8, pady=(4, 10))
            self.var_subs = tk.BooleanVar(value=False)
            self.chk_subs = ttk.Checkbutton(r3, text="內嵌字幕（中／英）",
                                            variable=self.var_subs)
            self.chk_subs.pack(side="left")
            ttk.Label(r3, text="登入 Cookie").pack(side="left", padx=(24, 0))
            self.var_cookie = tk.StringVar(value="不使用")
            ttk.Combobox(r3, textvariable=self.var_cookie, width=10,
                         state="readonly",
                         values=["不使用", "chrome", "edge", "firefox",
                                 "brave", "safari"]).pack(side="left", padx=6)

            # ---- 按鈕 ----
            f4 = ttk.Frame(self)
            f4.pack(fill="x", **pad)
            self.btn_start = ttk.Button(f4, text="開始下載", command=self._start)
            self.btn_start.pack(side="left")
            self.btn_cancel = ttk.Button(f4, text="取消", command=self._cancel,
                                         state="disabled")
            self.btn_cancel.pack(side="left", padx=8)
            ttk.Button(f4, text="開啟資料夾", command=self._open).pack(side="left")
            self.btn_update = ttk.Button(f4, text="更新 yt-dlp",
                                         command=self._update)
            self.btn_update.pack(side="left", padx=8)
            ttk.Button(f4, text="清空記錄", command=self._clear).pack(side="right")

            # ---- 進度 ----
            f5 = ttk.Frame(self)
            f5.pack(fill="x", **pad)
            self.pb = ttk.Progressbar(f5, mode="determinate", maximum=100)
            self.pb.pack(fill="x")
            self.var_stage = tk.StringVar(value="待命")
            ttk.Label(f5, textvariable=self.var_stage).pack(anchor="w", pady=(4, 0))

            # ---- 記錄 ----
            f6 = ttk.LabelFrame(self, text="執行記錄")
            f6.pack(fill="both", expand=True, **pad)
            w = ttk.Frame(f6)
            w.pack(fill="both", expand=True, padx=8, pady=8)
            self.txt_log = tk.Text(w, wrap="word", state="disabled", height=9,
                                   bg="#1e1e1e", fg="#d4d4d4")
            sb = ttk.Scrollbar(w, command=self.txt_log.yview)
            self.txt_log.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            self.txt_log.pack(side="left", fill="both", expand=True)

            self._on_fmt()
            self._log(f"{APP_NAME} {APP_VER} 已啟動。")
            self._log("首次按下下載時會自動取得 yt-dlp 與 ffmpeg，請稍候。")

        def _on_fmt(self, _e=None):
            spec = FORMATS[self.var_fmt.get()]
            self.var_hint.set("　" + spec["hint"])
            audio = spec["mode"] == "audio"
            self.cb_q.configure(state="disabled" if audio else "readonly")
            self.chk_subs.configure(state="disabled" if audio else "normal")
            if audio:
                self.var_subs.set(False)

        def _pick(self):
            d = filedialog.askdirectory(initialdir=self.var_out.get())
            if d:
                self.var_out.set(d)

        def _open(self):
            p = Path(self.var_out.get()).expanduser()
            p.mkdir(parents=True, exist_ok=True)
            if _plat() == "win":
                os.startfile(p)
            elif _plat() == "mac":
                subprocess.Popen(["open", str(p)])
            else:
                subprocess.Popen(["xdg-open", str(p)])

        def _clear(self):
            self.txt_log.configure(state="normal")
            self.txt_log.delete("1.0", "end")
            self.txt_log.configure(state="disabled")
            self.pb.stop()
            self.pb.configure(mode="determinate")
            self.pb["value"] = 0
            self.var_stage.set("待命")

        def _log(self, msg):
            self.txt_log.configure(state="normal")
            self.txt_log.insert("end", msg + "\n")
            self.txt_log.see("end")
            self.txt_log.configure(state="disabled")

        def _busy(self, on: bool, cancellable: bool):
            self.btn_start.configure(state="disabled" if on else "normal")
            self.btn_update.configure(state="disabled" if on else "normal")
            self.btn_cancel.configure(
                state="normal" if (on and cancellable) else "disabled")

        def _update(self):
            if self.worker or self.updater:
                return
            self._busy(True, cancellable=False)
            self.var_stage.set("更新 yt-dlp 中...")
            self.updater = UpdaterThread(self.q)
            self.updater.start()

        def _start(self):
            raw = self.txt_urls.get("1.0", "end").strip()
            seen, urls = set(), []
            for u in raw.splitlines():
                u = u.strip()
                if u and not u.startswith("#") and u not in seen:
                    seen.add(u)
                    urls.append(u)
            if not urls:
                messagebox.showwarning(APP_NAME, "請先貼上至少一個影片網址。")
                return

            outdir = Path(self.var_out.get()).expanduser()
            try:
                outdir.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                messagebox.showerror(APP_NAME, f"無法建立資料夾:\n{e}")
                return

            opts = {
                "outdir": str(outdir),
                "format": self.var_fmt.get(),
                "quality": self.var_q.get(),
                "subs": self.var_subs.get(),
                "cookies": self.var_cookie.get(),
            }
            self._busy(True, cancellable=True)
            self.pb.stop()
            self.pb.configure(mode="determinate")
            self.pb["value"] = 0
            self.var_stage.set("準備中...")
            self.worker = Downloader(urls, opts, self.q)
            self.worker.start()

        def _cancel(self):
            if self.worker:
                self.worker.cancel()
                self.var_stage.set("取消中...")

        def _pump(self):
            try:
                while True:
                    kind, payload = self.q.get_nowait()
                    if kind == "log":
                        self._log(payload)
                    elif kind == "stage":
                        self.var_stage.set(payload)
                    elif kind == "boot":
                        pct, text = payload
                        if pct is None:
                            # 無法得知百分比（例如解壓縮）→ 改用跑馬燈式進度條
                            if self.pb["mode"] != "indeterminate":
                                self.pb.configure(mode="indeterminate")
                                self.pb.start(12)
                        else:
                            if self.pb["mode"] != "determinate":
                                self.pb.stop()
                                self.pb.configure(mode="determinate")
                            self.pb["value"] = pct
                        self.var_stage.set(text)
                    elif kind == "prog":
                        pct, text = payload
                        if self.pb["mode"] != "determinate":
                            self.pb.stop()
                            self.pb.configure(mode="determinate")
                        try:
                            self.pb["value"] = float(pct.replace("%", "").strip())
                        except ValueError:
                            pass
                        self.var_stage.set(text)
                    elif kind == "upd_done":
                        self.pb.stop()
                        self.pb.configure(mode="determinate")
                        self.pb["value"] = 0
                        self.var_stage.set("更新結束")
                        self._busy(False, cancellable=False)
                        self.updater = None
                    elif kind == "done":
                        ok, fail = payload
                        self.pb.stop()
                        self.pb.configure(mode="determinate")
                        self.var_stage.set(f"結束：成功 {ok}、失敗 {fail}")
                        self._log(f"\n===== 結束：成功 {ok} 支、失敗 {fail} 支 =====")
                        self._busy(False, cancellable=False)
                        self.worker = None
            except queue.Empty:
                pass
            self.after(100, self._pump)

    app = App()
    try:
        app.tk.call("tk", "scaling", 1.3)
    except Exception:
        pass
    app.mainloop()


# =====================================================================
# 進入點
# =====================================================================

def self_check() -> int:
    """不開視窗的健檢，用來驗證打包後的執行檔是否正常。"""
    print(f"{APP_NAME} {APP_VER}")
    print(f"平台       : {_plat()}")
    print(f"打包模式   : {getattr(sys, 'frozen', False)}")
    print(f"程式位置   : {app_dir()}")
    print(f"bin 資料夾 : {BIN_DIR}")
    print(f"格式選項   : {len(FORMATS)} 種")
    for k in FORMATS:
        print(f"             - {k}")
    try:
        import tkinter  # noqa: F401
        print("tkinter    : OK")
    except ImportError:
        print("tkinter    : 缺少（Linux 請安裝 python3-tk）")
        return 1

    y = find_ytdlp()
    print(f"yt-dlp     : {y or '尚未取得（首次下載時自動抓）'}")
    if y:
        ver, age = ytdlp_version(y)
        line = f"  版本     : {ver or '取不到'}"
        if age is not None:
            line += f"（{age} 天前發布）"
            if age > STALE_DAYS:
                line += "  ← 建議更新"
        print(line)
    print(f"ffmpeg     : {find_ffmpeg() or '尚未取得（首次下載時自動抓）'}")
    return 0


def cli_update() -> int:
    """不開視窗，只更新 yt-dlp。"""
    def log(s):
        print(s, flush=True)

    y = find_ytdlp()
    if not y:
        log("找不到 yt-dlp，改為下載最新版...")
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        target = BIN_DIR / _exe("yt-dlp")
        try:
            _download(YTDLP_URLS[_plat()], target, log)
            if _plat() != "win":
                target.chmod(0o755)
            log("完成。")
            return 0
        except Exception as e:
            log(f"下載失敗: {e}")
            return 1

    ok, _ = update_ytdlp(y, log)
    return 0 if ok else 1


def _force_utf8_output() -> None:
    """Windows 的預設輸出編碼（cp950 / cp1252）印不出部分中文，輸出被導向
    管線時會讓整支程式 crash。指令列模式先把 stdout / stderr 轉成 UTF-8。
    打包成 --windowed 時 stdout 可能是 None，所以整段都要容錯。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


if __name__ == "__main__":
    if "--check" in sys.argv:
        _force_utf8_output()
        sys.exit(self_check())
    if "--update" in sys.argv:
        _force_utf8_output()
        sys.exit(cli_update())
    launch_gui()
