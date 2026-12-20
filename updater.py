# -*- coding: utf-8 -*-
"""自动更新：查 GitHub Releases、下载 zip、生成替换脚本。

- 不联网上传任何本机数据；只 GET GitHub 公开 API/下载公开 release 资源。
- token 不参与：仓库是公开的，用匿名 API 即可。
- 真正替换发生在程序退出后，由生成的 .bat 完成（exe 运行时文件被占用）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

REPO = "AnSleeper/QQPromptCollector"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
API_TAG = f"https://api.github.com/repos/{REPO}/releases/tags/{{tag}}"
UA = "QQPromptCollector-update-checker"


def version_tuple(v: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", v or "")
    return tuple(int(x) for x in nums[:4]) if nums else (0,)


def _get(url: str, timeout: int = 12) -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def check_update(current: str, timeout: int = 12) -> dict:
    """返回 {available, latest, notes, html_url, asset_name, asset_url, error}。"""
    out = {
        "available": False, "latest": "", "notes": "", "html_url": "",
        "asset_name": "", "asset_url": "", "error": "",
    }
    try:
        data = json.loads(_get(API_LATEST, timeout).decode("utf-8"))
        tag = str(data.get("tag_name") or "")
        out["latest"] = tag
        out["notes"] = str(data.get("body") or "").strip()
        out["html_url"] = str(data.get("html_url") or f"https://github.com/{REPO}/releases/latest")
        for asset in data.get("assets") or []:
            name = str(asset.get("name") or "")
            if name.lower().endswith(".zip"):
                out["asset_name"] = name
                out["asset_url"] = str(asset.get("browser_download_url") or "")
                break
        out["available"] = bool(tag) and version_tuple(tag) > version_tuple(current)
        if out["available"] and not out["asset_url"]:
            out["error"] = "发现新版本，但该版本没有附带 zip 安装包"
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            out["error"] = "仓库还没有发布版本"
        else:
            out["error"] = f"检查更新失败：HTTP {exc.code}"
    except Exception as exc:
        out["error"] = f"检查更新失败：{type(exc).__name__}: {exc}"
    return out


def app_dir() -> Path:
    """exe 所在目录（打包后 / 源码运行时都返回程序目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def temp_update_dir() -> Path:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    name = f"QQPromptCollector_update_{stamp}"
    try:
        base = app_dir().parent
        if not os.access(base, os.W_OK):
            raise OSError("no write permission")
        p = base / name
        p.mkdir(parents=True, exist_ok=True)
        return p
    except Exception:
        base = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "QQPromptCollector" / "updates"
        p = base / name
        p.mkdir(parents=True, exist_ok=True)
        return p


def cleanup_old_updates(keep: Path | None = None):
    """启动时清理上次留下的临时更新目录。"""
    try:
        bases = [app_dir().parent,
                 Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "QQPromptCollector" / "updates"]
        for base in bases:
            for p in base.glob("QQPromptCollector_update_*"):
                if not p.is_dir() or (keep and p == keep):
                    continue
                try:
                    shutil.rmtree(p)
                except OSError:
                    pass
    except Exception:
        pass


def _download_with_powershell(url: str, path: Path, on_progress=None) -> None:
    """urllib 被系统代理挡住时，改用 Windows 自带的 Invoke-WebRequest。"""
    import subprocess

    ps = (
        "$ProgressPreference='SilentlyContinue'; "
        "Invoke-WebRequest -Uri '" + url.replace("'", "''") + "' "
        "-OutFile '" + str(path).replace("'", "''") + "' "
        "-UseBasicParsing -TimeoutSec 300"
    )
    if on_progress:
        try:
            on_progress(-1)
        except Exception:
            pass
    p = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        capture_output=True, text=True, timeout=360,
    )
    if p.returncode != 0 or not path.exists():
        raise RuntimeError(f"PowerShell 下载失败：{(p.stderr or p.stdout or '')[:200]}")


def download_update(url: str, tmpdir: Path, on_progress=None) -> Path:
    """下载 release zip 到临时目录，返回 zip 路径。

    优先 urllib；遇到系统代理 502 / 连接被拒时，回退 PowerShell。
    """
    if not url:
        raise RuntimeError("下载地址为空")
    zip_path = tmpdir / "update.zip"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r, open(zip_path, "wb") as fh:
            total = 0
            length = r.headers.get("Content-Length")
            try:
                total = int(length) if length else 0
            except ValueError:
                total = 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                fh.write(chunk)
                total += len(chunk)
                if on_progress and total % (1 << 20) < (1 << 16):
                    try:
                        on_progress(total)
                    except Exception:
                        pass
        return zip_path
    except Exception:
        if zip_path.exists():
            try:
                zip_path.unlink()
            except OSError:
                pass
        _download_with_powershell(url, zip_path, on_progress)
        return zip_path


def _find_payload_root(extracted: Path) -> Path:
    """zip 通常含一层 QQPromptCollector/；找到含 QQPromptCollector.exe 的目录。"""
    if (extracted / "QQPromptCollector.exe").is_file():
        return extracted
    for p in extracted.iterdir():
        if p.is_dir() and (p / "QQPromptCollector.exe").is_file():
            return p
    raise RuntimeError("压缩包里找不到 QQPromptCollector.exe")


def write_update_bat(tmpdir: Path, payload_dir: Path, dst_dir: Path, pid: int) -> Path:
    """写一个 bat：等本进程退出 → 覆盖程序目录 → 启动新 exe → 清理临时目录。"""
    bat = tmpdir / "apply_update.bat"
    src = str(payload_dir)
    dst = str(dst_dir)
    tmp = str(tmpdir)
    lines = [
        "@echo off",
        "setlocal",
        f"set PID={pid}",
        f'set SRC="{src}"',
        f'set DST="{dst}"',
        f'set TMP="{tmp}"',
        ":wait",
        'tasklist /FI "PID eq %PID%" /NH 2>nul | findstr /I "%PID%" >nul',
        "if errorlevel 1 goto replace",
        "ping -n 2 127.0.0.1 >nul",
        "goto wait",
        ":replace",
        'robocopy %SRC% %DST% /E /R:1 /W:1 /NFL /NDL /NJH /NJS /NP >nul',
        'if exist "%DST%\\QQPromptCollector.exe" start "" "%DST%\\QQPromptCollector.exe"',
        'endlocal',
        "exit /b 0",
    ]
    bat.write_text("\r\n".join(lines) + "\r\n", encoding="gbk", errors="replace")
    return bat


def apply_update(zip_path: Path, on_log=None) -> Path:
    """解压并生成替换脚本；返回 bat 路径。真正替换在程序退出后。"""
    def log(s):
        if on_log:
            try:
                on_log(s)
            except Exception:
                pass

    tmpdir = zip_path.parent
    extracted = tmpdir / "extracted"
    if extracted.exists():
        shutil.rmtree(extracted)
    extracted.mkdir(parents=True, exist_ok=True)
    log("正在解压更新包…")
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(extracted)
    payload = _find_payload_root(extracted)
    dst = app_dir()
    if not os.access(dst, os.W_OK):
        raise RuntimeError("程序目录没有写权限，无法自动替换；请手动下载安装")
    bat = write_update_bat(tmpdir, payload, dst, os.getpid())
    log("更新包已就绪；程序退出后会自动替换并重启")
    return bat


def start_apply(bat: Path) -> None:
    """启动替换脚本后立即返回（不等待）。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | 0x00000008  # DETACHED_PROCESS
    subprocess.Popen(["cmd", "/c", str(bat)], creationflags=flags, close_fds=True)
