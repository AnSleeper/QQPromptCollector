# -*- coding: utf-8 -*-
"""QQ 群聊提示词收集器 —— 核心引擎。

功能：探测 QQ 安装/数据目录/账号 → 抓取数据库口令 → 解密 → 扫描提示词 → 写 md。
不含任何个人信息：路径、账号、群号、密钥全部运行时检测或由用户选择。
"""
from __future__ import annotations

import ctypes
import json
import mmap
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from ntqq_exporter.decrypt import (  # noqa: E402
    PAGE_SIZE, EXT_HEADER, derive_key, read_salt, probe_key, decrypt_database,
)
from ntqq_exporter.protobuf import decode_message  # noqa: E402
from ntqq_exporter.frida_hook import HOOK_SCRIPT, locate_key_functions  # noqa: E402
import rules  # noqa: E402

APP_NAME = "QQPromptCollector"
APP_VERSION = "1.0.12"
INTERVAL = 60  # 仅供参考：定时循环已注释停用

DEFAULT_FORMATS = ["md"]  # 默认只勾 md；界面里可多选
SUPPORTED_FORMATS = ["md", "txt", "csv", "xlsx", "jsonl", "html"]


class EngineError(Exception):
    """可直接展示给用户的错误。"""


class ScanDatabaseError(EngineError):
    """明文快照损坏（多为解密时 QQ 正在写入/checkpoint），调用方应重新解密后再扫。"""


def app_root() -> Path:
    """程序所在目录（源码运行时=脚本目录，打包后=exe 所在目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def legacy_dir() -> Path:
    """旧版把数据放在 %LOCALAPPDATA%\\QQPromptCollector，这里只为迁移用。"""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME


def local_dir() -> Path:
    """数据目录：跟着程序包走，C 盘零占用。"""
    return app_root() / "_data"


def migration_marker_path() -> Path:
    return local_dir() / ".legacy_migrated"


def migrate_legacy_data() -> tuple[bool, str]:
    """一次性检测旧 AppData 数据：复制必要文件后删除旧目录，并写标记。

    按主人要求：只检测一次，之后静默；旧目录有 config/rules/state 任一即认作本程序数据。
    """
    marker = migration_marker_path()
    if marker.exists():
        return False, ""
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        src = legacy_dir()
        dst = local_dir()
        if src.exists() and src.resolve() != dst.resolve():
            names = {p.name for p in src.iterdir() if p.is_file()}
            if names & {"config.json", "rules.toml", "state.json"}:
                for rel in ("config.json", "rules.toml", "RULES.md",
                            "work/prompt_records.jsonl", "work/state.json"):
                    s, d = src / rel, dst / rel
                    if s.is_file():
                        try:
                            d.parent.mkdir(parents=True, exist_ok=True)
                            if not d.exists() or d.stat().st_size == 0:
                                shutil.copy2(s, d)
                        except OSError:
                            pass
                try:
                    shutil.rmtree(src)
                except OSError:
                    pass
        marker.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
    except Exception:
        try:
            marker.write_text("migrated", encoding="utf-8")
        except Exception:
            pass
    return True, ""


def work_dir() -> Path:
    return local_dir() / "work"


def config_path() -> Path:
    return local_dir() / "config.json"


def rules_path() -> Path:
    return local_dir() / "rules.toml"


def rules_doc_path() -> Path:
    return local_dir() / "RULES.md"


def snapshot_files() -> dict[str, Path]:
    """返回本程序生成的明文快照文件。"""
    wd = work_dir()
    return {
        "nt_msg_plain.db": wd / "nt_msg_plain.db",
        "group_info_plain.db": wd / "group_info_plain.db",
    }


def snapshot_stats() -> list[tuple[str, Path, int]]:
    """返回 [(显示名, 路径, 字节数)]，不存在的文件字节数为 0。"""
    out = []
    for name, p in snapshot_files().items():
        try:
            size = p.stat().st_size if p.exists() else 0
        except OSError:
            size = 0
        out.append((name, p, size))
    return out


def delete_snapshots() -> tuple[list[str], list[str]]:
    """删除快照及 SQLite 附属文件；返回 (已删除路径, 失败信息)。"""
    deleted, errors = [], []
    for name, p in snapshot_files().items():
        for q in (p, Path(str(p) + "-shm"), Path(str(p) + "-wal")):
            if not q.exists():
                continue
            try:
                q.unlink()
                deleted.append(str(q))
            except OSError as exc:
                errors.append(f"{q.name}: {exc}")
    return deleted, errors


def init_rules() -> tuple[bool, str]:
    """确保 rules.toml / RULES.md 存在并加载规则；返回 (是否成功, 提示)。"""
    try:
        rules.ensure_doc(rules_doc_path())
    except Exception:
        pass
    try:
        return rules.load_file(rules_path())
    except Exception as exc:
        return False, f"读取规则失败（用默认规则）：{exc}"


def load_config() -> dict:
    try:
        return json.loads(config_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(cfg: dict) -> None:
    try:
        config_path().parent.mkdir(parents=True, exist_ok=True)
        config_path().write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------- 检测 QQ
def _run_qq_pids() -> list[int]:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq QQ.exe", "/FO", "CSV", "/NH"],
            capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except Exception:
        return []
    pids = []
    for line in out.decode("gbk", "replace").splitlines():
        parts = [p.strip().strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[0].lower() == "qq.exe":
            try:
                pids.append(int(parts[1]))
            except ValueError:
                pass
    return pids


def _proc_image_path(pid: int) -> str | None:
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return buf.value
        finally:
            k32.CloseHandle(h)
    except Exception:
        pass
    return None


def _reg_values(hive, path: str) -> list[str]:
    out = []
    try:
        import winreg
        with winreg.OpenKey(hive, path) as key:
            for i in range(0, 64):
                try:
                    name, val, _ = winreg.EnumValue(key, i)
                except OSError:
                    break
                if isinstance(val, str):
                    out.append(val)
    except Exception:
        pass
    return out


def _parse_exe_from_cmd(cmd: str) -> str | None:
    cmd = (cmd or "").strip()
    if not cmd:
        return None
    if cmd.startswith('"'):
        end = cmd.find('"', 1)
        if end > 0:
            return cmd[1:end]
    exe = cmd.split(" ")[0]
    return exe if exe.lower().endswith(".exe") else None


def find_install() -> str | None:
    """找 QQ 安装目录（含 versions/<ver>/resources/app/wrapper.node）。"""
    cands: list[Path] = []

    for pid in _run_qq_pids():
        p = _proc_image_path(pid)
        if p:
            cands.append(Path(p).parent)

    try:
        import winreg
        # 常见：卸载项 / 安装项
        for hive, path, names in (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\QQ", ("UninstallString", "InstallLocation")),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\QQ", ("UninstallString", "InstallLocation")),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\NTQQ", ("UninstallString", "InstallLocation")),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\NTQQ", ("UninstallString", "InstallLocation")),
            (winreg.HKEY_CURRENT_USER, r"Software\Tencent\QQNT", ("InstallPath", "Install Dir", "Path")),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Tencent\QQNT", ("InstallPath", "Install Dir", "Path")),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Tencent\QQNT", ("InstallPath", "Install Dir", "Path")),
        ):
            try:
                with winreg.OpenKey(hive, path) as key:
                    for nm in names:
                        try:
                            v, _ = winreg.QueryValueEx(key, nm)
                        except OSError:
                            continue
                        if isinstance(v, str):
                            exe = _parse_exe_from_cmd(v) if nm == "UninstallString" else v
                            if exe:
                                cands.append(Path(exe).parent)
            except Exception:
                continue
    except Exception:
        pass

    la = os.environ.get("LOCALAPPDATA", "")
    for p in (
        r"C:\Program Files\Tencent\QQNT", r"C:\Program Files (x86)\Tencent\QQNT",
        r"C:\Program Files\Tencent\QQ", r"C:\Program Files (x86)\Tencent\QQ",
        r"C:\QQNT",
        os.path.join(la, r"Programs\Tencent\QQNT") if la else "",
    ):
        if p:
            cands.append(Path(p))

    for c in cands:
        try:
            if (c / "versions").is_dir():
                return str(c)
        except OSError:
            continue
    return None


def _file_contains(path: Path, needle: bytes, chunk: int = 8 << 20) -> bool:
    """分块查文件里有没有某段字节（避免把 100MB+ 的 wrapper 整个读进内存）。"""
    try:
        tail = b""
        with open(path, "rb") as fh:
            while True:
                b = fh.read(chunk)
                if not b:
                    return False
                buf = tail + b
                if needle in buf:
                    return True
                tail = buf[-len(needle):]
    except OSError:
        return False


def find_wrapper(install_dir: str | None) -> tuple[str | None, str | None]:
    """在安装目录里找带密钥锚点的 wrapper.node，返回 (路径, 版本目录名)。"""
    if not install_dir:
        return None, None
    vr = Path(install_dir) / "versions"
    try:
        names = [d.name for d in vr.iterdir() if d.is_dir()]
    except OSError:
        return None, None
    names.sort(reverse=True)
    for n in names:
        w = vr / n / "resources" / "app" / "wrapper.node"
        if not w.is_file():
            continue
        if _file_contains(w, b"nt_sqlite3_key_v2"):
            return str(w), n
    return None, None


def is_data_root(p: str | None) -> bool:
    if not p:
        return False
    root = Path(p)
    try:
        for sub in root.iterdir():
            if sub.is_dir() and (sub / "nt_qq" / "nt_db" / "nt_msg.db").is_file():
                return True
    except OSError:
        pass
    return False


def _fixed_drives() -> list[str]:
    out = []
    for ch in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        r = ch + ":\\"
        try:
            if ctypes.windll.kernel32.GetDriveTypeW(r) == 3:  # DRIVE_FIXED
                out.append(r)
        except Exception:
            pass
    return out


def find_data_roots() -> list[str]:
    """找 'Tencent Files' 数据目录（含 <QQ号>\\nt_qq\\nt_db\\nt_msg.db）。"""
    roots: list[str] = []
    home = Path.home()
    for r in (home / "Documents" / "Tencent Files",
              home / "OneDrive" / "Documents" / "Tencent Files"):
        if is_data_root(str(r)):
            roots.append(str(r))

    skip = {"Windows", "Program Files", "Program Files (x86)", "ProgramData",
            "$Recycle.Bin", "System Volume Information", "Users", "Recovery",
            "PerfLogs", "MSOCache", "Config.Msi"}
    for dr in _fixed_drives():
        d = Path(dr)
        if is_data_root(str(d / "Tencent Files")):
            roots.append(str(d / "Tencent Files"))
        try:
            for top in d.iterdir():
                try:
                    if not top.is_dir() or top.name in skip:
                        continue
                    cand = top / "Tencent Files"
                    if is_data_root(str(cand)):
                        roots.append(str(cand))
                except OSError:
                    continue
        except OSError:
            continue

    seen, res = set(), []
    for r in roots:
        k = os.path.normcase(os.path.abspath(r))
        if k not in seen:
            seen.add(k)
            res.append(r)
    return res


def list_accounts(data_root: str) -> list[dict]:
    out = []
    try:
        subs = list(Path(data_root).iterdir())
    except OSError:
        return out
    for sub in subs:
        try:
            if not sub.is_dir():
                continue
            db = sub / "nt_qq" / "nt_db" / "nt_msg.db"
            if not db.is_file():
                continue
            st = db.stat()
            out.append({
                "uin": sub.name,
                "db": str(db),
                "db_mtime": st.st_mtime,
                "db_size": st.st_size,
                "group_db": str(sub / "nt_qq" / "nt_db" / "group_info.db"),
                "dir": str(sub),
            })
        except OSError:
            continue
    out.sort(key=lambda a: a["db_mtime"], reverse=True)
    return out


def detect_all() -> dict:
    install = find_install()
    wrapper, version = find_wrapper(install)
    roots = find_data_roots()
    return {
        "install_dir": install,
        "wrapper": wrapper,
        "version": version,
        "data_roots": roots,
    }


# ---------------------------------------------------------------- 抓口令
def _frida():
    try:
        import frida
        return frida
    except ImportError as exc:
        raise EngineError("缺少 frida 组件，无法读取密钥。") from exc


def qq_pids() -> list[int]:
    frida = _frida()
    dev = frida.get_local_device()
    try:
        procs = dev.enumerate_processes()
    except Exception:
        return []
    return [p.pid for p in procs if (p.name or "").lower() == "qq.exe"]


def _wrapper_modules(pid: int) -> list[dict]:
    """列出某 QQ 进程已加载的 wrapper.node 模块信息（name/path/base/size）。"""
    frida = _frida()
    dev = frida.get_local_device()
    try:
        sess = dev.attach(pid)
    except Exception:
        return []
    mods: list = []
    try:
        try:
            sc = sess.create_script(
                "var ms=Process.enumerateModules()"
                ".filter(m=>m.name.toLowerCase().indexOf('wrapper')>=0);"
                "send(ms.map(m=>({name:m.name,path:m.path,base:m.base.toString(),size:m.size})));"
            )
            sc.on("message", lambda m, d: mods.extend(m.get("payload") or []))
            sc.load()
            time.sleep(0.3)
        except Exception:
            pass
    finally:
        try:
            sess.detach()
        except Exception:
            pass
    return mods


def find_main_process() -> int | None:
    """加载了 wrapper.node 的那个 QQ 进程才是主进程。"""
    pids = qq_pids()
    if not pids:
        return None
    for pid in pids:
        if _wrapper_modules(pid):
            return pid
    return pids[0]


def loaded_wrapper_path(pid: int) -> str | None:
    """运行中 QQ 实际加载的 wrapper.node 文件路径。

    QQ 自动更新会先把新版本目录下载到 `versions\\`，但进程没重启时仍在用
    旧版 `wrapper.node`。按目录名挑"最新版"会选到尚未生效的新文件，
    用它的 RVA 挂钩会错位、永远等不到口令。
    """
    for m in _wrapper_modules(pid):
        p = (m.get("path") or "").strip()
        if p and Path(p).is_file():
            return p
    return None


def grab_key(wrapper_path: str, target_db: str, timeout: int = 90, on_log=None) -> bytes:
    """挂钩 QQ 进程，抓取能解开 target_db 的口令（16 字节）。"""
    def _log(msg: str):
        if on_log:
            try:
                on_log(msg)
            except Exception:
                pass

    frida = _frida()
    pid = find_main_process()
    if not pid:
        raise EngineError("没有检测到运行中的 QQ。请先打开 QQ 并登录后再试。")

    # QQ 自动更新后，磁盘上可能已下载新版本目录，但运行中的进程仍在使用旧版
    # wrapper.node；必须按进程实际加载的文件定位函数，否则 RVA 错位抓不到口令。
    runtime_wrapper = None
    try:
        runtime_wrapper = loaded_wrapper_path(pid)
    except Exception:
        runtime_wrapper = None

    locate_path = runtime_wrapper or wrapper_path
    if (runtime_wrapper and wrapper_path
            and os.path.normcase(runtime_wrapper) != os.path.normcase(wrapper_path)):
        _log(f"运行中的 QQ 与磁盘最新版不一致，按实际加载的 wrapper.node 挂钩：{runtime_wrapper}")
    try:
        specs = locate_key_functions(locate_path)
    except Exception as exc:
        if locate_path != wrapper_path:
            try:
                specs = locate_key_functions(wrapper_path)
            except Exception as exc2:
                raise EngineError(f"无法解析 wrapper.node：{exc2}") from exc2
        else:
            raise EngineError(f"无法解析 wrapper.node：{exc}") from exc

    _log(f"已连接 QQ 主进程（PID {pid}），挂钩等待口令…")
    _log("提示：如果几秒内没反应，请在 QQ 里点开任意一个群聊窗口（或消息管理器），会立刻触发。")
    dev = frida.get_local_device()
    try:
        sess = dev.attach(pid)
    except Exception as exc:
        raise EngineError(f"连接 QQ 进程失败：{exc}") from exc
    try:
        script = sess.create_script(
            HOOK_SCRIPT.replace("%SPECS%", ", ".join(s.to_js() for s in specs))
        )
        q: queue.Queue = queue.Queue()

        def on_msg(message, data):
            if message.get("type") != "send":
                return
            p = message.get("payload") or {}
            k = p.get("key")
            if k:
                try:
                    q.put(bytes.fromhex(k))
                except ValueError:
                    pass

        script.on("message", on_msg)
        script.load()

        t0 = time.time()
        tried: set[bytes] = set()
        last_note = t0
        while time.time() - t0 < timeout:
            try:
                secret = q.get(timeout=0.5)
            except queue.Empty:
                if time.time() - last_note > 15:
                    last_note = time.time()
                    _log(f"正在等待 QQ 打开数据库…（已等 {int(time.time() - t0)} 秒）")
                continue
            if secret in tried:
                continue
            tried.add(secret)
            _log(f"抓到候选口令（{len(tried)}），正在验证…")
            try:
                key, _info = probe_key(target_db, secret)
            except Exception:
                continue
            if key:
                _log("口令验证通过")
                return secret

        raise EngineError(
            "等待超时：没抓到能解开该账号数据库的口令。\n"
            "建议：确认 QQ 已登录，然后在 QQ 里点开任意群聊 / 消息管理器后再点一次运行。"
        )
    finally:
        try:
            sess.detach()
        except Exception:
            pass


# ---------------------------------------------------------------- 解密 / 群信息
def _wal_salt(path: str) -> bytes | None:
    """读 WAL 头部 salt（代数）；读不到返回 None。

    只看 salt 不看 mtime：QQ 几乎每秒往 WAL 追加新帧，追加是安全的（取到的
    只是某个更早的已提交时刻），只有 checkpoint 把 WAL 换代（salt 变）或
    主库被改写才会让这次拷贝前后代次对不上。
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(24)
    except OSError:
        return None
    if len(head) < 24:
        return None
    return head[16:24]


def _copy_db_with_wal(src: str, dst: str) -> None:
    """先快速拷贝加密主库 + 同目录 -wal，再离线解密。

    QQ 在跑时主库/WAL 每几秒就可能被 checkpoint 改写；边读 3GB 边解密要十几秒，
    期间主库被改会把 B 树撕坏（database disk image is malformed）。
    拷贝只要几秒；抄前/抄后比对「主库 mtime+size」与「WAL salt(代数)」，
    拷贝期间主库被改写或 WAL 换代就重抄（WAL 只是追加不算变化）。
    """
    wal_src = src + "-wal"
    wal_dst = dst + "-wal"
    for _ in range(3):
        try:
            s0 = os.stat(src)
        except OSError:
            s0 = None
        wal_has0 = os.path.isfile(wal_src)
        wal0 = _wal_salt(wal_src) if wal_has0 else None
        shutil.copyfile(src, dst)
        if wal_has0:
            try:
                shutil.copyfile(wal_src, wal_dst)
            except OSError:
                try:
                    os.remove(wal_dst)
                except OSError:
                    pass
        else:
            try:
                if os.path.exists(wal_dst):
                    os.remove(wal_dst)
            except OSError:
                pass
        try:
            s1 = os.stat(src)
        except OSError:
            break
        wal_has1 = os.path.isfile(wal_src)
        wal1 = _wal_salt(wal_src) if wal_has1 else None
        same_main = s0 is not None and (s0.st_mtime_ns, s0.st_size) == (s1.st_mtime_ns, s1.st_size)
        same_wal = wal0 == wal1 and wal_has0 == wal_has1
        if same_main and same_wal:
            break


def decrypt_to(src: str, dst: str, secret: bytes) -> None:
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    tmp = dst + ".tmp"
    cpy = dst + ".src.tmp"
    cwal = cpy + "-wal"
    try:
        _copy_db_with_wal(str(src), cpy)
        decrypt_database(cpy, tmp, [secret], merge_wal=True)
        os.replace(tmp, dst)
    finally:
        for p in (tmp, cpy, cwal):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass


def validate_key(db_path: str, secret: bytes) -> bool:
    try:
        key, _info = probe_key(db_path, secret)
        return bool(key)
    except Exception:
        return False


def load_group_list(account: dict, secret: bytes, wd: Path) -> list[dict]:
    """解密 group_info.db 并读取群列表。"""
    gsrc = account.get("group_db")
    if not gsrc or not Path(gsrc).is_file():
        raise EngineError("找不到 group_info.db（群信息库）。")
    gout = wd / "group_info_plain.db"
    wd.mkdir(parents=True, exist_ok=True)
    decrypt_to(gsrc, str(gout), secret)
    con = sqlite3.connect(str(gout))
    try:
        rows = con.execute(
            'select "60001","60007" from group_list order by "60001"'
        ).fetchall()
    finally:
        con.close()
    out = []
    for gid, name in rows:
        if gid is None:
            continue
        out.append({"id": int(gid), "name": str(name or "").strip() or str(gid)})
    return out


def _nick(group_db: Path, grp: int, uid: str) -> str:
    try:
        con = sqlite3.connect(f"file:{group_db}?mode=ro", uri=True)
        try:
            row = con.execute(
                'select "20002","64003" from group_member3 where "60001"=? and "1000"=? limit 1',
                (grp, uid),
            ).fetchone()
        finally:
            con.close()
        if row:
            if row[0]:
                return str(row[0])
            if row[1]:
                return str(row[1])
    except Exception:
        pass
    return uid or "未知"


# ---------------------------------------------------------------- 归档 / 扫描 / md
def archive_path() -> Path:
    return work_dir() / "prompt_records.jsonl"


def state_path() -> Path:
    return work_dir() / "state.json"


def _fmt_ts(ts) -> tuple[str, str]:
    try:
        lt = time.localtime(int(ts))
        return time.strftime("%Y-%m-%d", lt), time.strftime("%H:%M:%S", lt)
    except Exception:
        return time.strftime("%Y-%m-%d"), "00:00:00"


def load_archive(path: Path | None = None) -> dict:
    recs = {}
    p = path or archive_path()
    if not p.exists():
        return recs
    try:
        with open(p, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                    recs[(str(r.get("uin", "")), int(r["rowid"]))] = r
                except Exception:
                    continue
    except OSError:
        pass
    return recs


def _load_state(path: Path | None = None) -> dict:
    p = path or state_path()
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(st: dict, path: Path | None = None) -> None:
    p = path or state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def reset_scan_progress(uin: str) -> None:
    """把指定账号的断点清零，用于起始日期变化后重扫。"""
    st = _load_state()
    st.setdefault("accounts", {})[uin] = {"last_rowid": 0, "last_scan_ts": 0}
    _save_state(st)


def _day_buckets(start_ts: int, end_ts: int) -> list[int]:
    """本地日期桶列表：每天 00:00 的 epoch 秒（对应 40058 字段，且有索引）。"""
    d = date.fromtimestamp(start_ts)
    end = date.fromtimestamp(end_ts)
    out: list[int] = []
    while d <= end and len(out) < 4000:
        out.append(int(time.mktime((d.year, d.month, d.day, 0, 0, 0, 0, 0, -1))))
        d += timedelta(days=1)
    return out


def scan_plain_db(
    plain_db: Path, group_db: Path, account: dict,
    groups: list[dict], out_dir: Path, on_log=None, formats: list[str] | None = None,
    min_ts: int | None = None,
) -> dict:
    """按「群 + 日期桶(40058)」扫描提示词，追加归档并重写受影响日期。

    不用 rowid 当增量游标：QQ 的 rowid 会回跳（新消息可能拿到比旧消息更小的
    rowid），`rowid > last_rowid` 会整批漏掉新消息。改成按群+当天桶走
    (40027,40058) 索引扫，用归档 (uin,rowid) 去重；断点记 last_scan_ts
    （扫描完成时刻），下次从它往前留 2 天重叠重扫，避免跨天/延迟入库漏消息。
    """
    def _log(msg):
        if on_log:
            try:
                on_log(msg)
            except Exception:
                pass

    uin = str(account["uin"])
    gids = [int(g["id"]) for g in groups]
    gnames = {int(g["id"]): str(g.get("name", "")) for g in groups}
    order = {gid: i for i, gid in enumerate(gids)}
    new_cnt = 0
    affected: set[str] = set()
    scanned = 0
    max_rowid = 0

    st = _load_state()
    acct_st = st.get("accounts", {}).get(uin, {}) or {}
    last_rowid = int(acct_st.get("last_rowid", 0) or 0)
    last_scan_ts = acct_st.get("last_scan_ts")
    try:
        last_scan_ts = int(last_scan_ts) if last_scan_ts else 0
    except (TypeError, ValueError):
        last_scan_ts = 0

    # 下界：有 last_scan_ts 从它往前 2 天重叠；否则从起始日期（或最早消息）开始
    lower_ts: int | None = min_ts
    if last_scan_ts > 0:
        overlap = last_scan_ts - 2 * 86400
        lower_ts = overlap if min_ts is None else max(int(min_ts), overlap)

    if lower_ts is None:
        # 不限日期：从各目标群最早一条消息的日期桶开始（走索引，快）
        con0 = sqlite3.connect(f"file:{plain_db}?mode=ro", uri=True)
        try:
            for gid in gids:
                r = con0.execute(
                    'select min("40058") from group_msg_table where "40027"=?', (gid,)
                ).fetchone()
                if r and r[0]:
                    v = int(r[0])
                    lower_ts = v if lower_ts is None else min(lower_ts, v)
        except sqlite3.DatabaseError:
            pass
        finally:
            con0.close()
    if lower_ts is None:
        lower_ts = int(time.time())

    buckets = _day_buckets(lower_ts, int(time.time()))
    recs = load_archive()
    pending: list[dict] = []
    con = sqlite3.connect(f"file:{plain_db}?mode=ro", uri=True)
    try:
        cur = con.cursor()
        for b in buckets:
            for gid in gids:
                try:
                    rows = cur.execute(
                        'select rowid,"40050","40020","40800" from group_msg_table '
                        'where "40027"=? and "40058"=?', (gid, b)
                    ).fetchall()
                except sqlite3.DatabaseError as exc:
                    day_s = time.strftime("%Y-%m-%d", time.localtime(b))
                    raise ScanDatabaseError(f"快照损坏（群 {gid} 日期 {day_s}）：{exc}") from exc
                for rowid, ts, sender, blob in rows:
                    scanned += 1
                    try:
                        ts_i = int(ts)
                        rid = int(rowid)
                    except (TypeError, ValueError):
                        continue
                    if not ts_i or ts_i < 1577836800:  # 2020 前当脏数据
                        continue
                    if min_ts is not None and ts_i < int(min_ts):
                        continue
                    if rid > max_rowid:
                        max_rowid = rid
                    if (uin, rid) in recs:
                        continue
                    try:
                        d = decode_message(blob)
                    except Exception:
                        continue
                    if d.get("type") not in (1, 2) and not d.get("text"):
                        continue
                    text = d.get("text") or ""
                    if not text:
                        continue
                    r = rules.classify(text)
                    if not r.get("ok"):
                        continue
                    clean = rules.strip_prefix(text).strip()
                    if not clean:
                        continue
                    rec = {
                        "uin": uin, "rowid": rid, "grp": gid,
                        "gname": gnames.get(gid, str(gid)),
                        "ts": ts_i, "sender": sender or "",
                        "nick": _nick(group_db, gid, sender or ""),
                        "text": clean, "score": r.get("score", 0),
                    }
                    pending.append(rec)
                    recs[(uin, rid)] = rec
                    affected.add(_fmt_ts(ts_i)[0])
                    new_cnt += 1
    except sqlite3.DatabaseError as exc:
        _log(f"扫描消息出错：{exc}")
        raise ScanDatabaseError(f"快照损坏：{exc}") from exc
    finally:
        con.close()

    # 方案A：全部日期桶都扫完、无异常才落盘（先攒后写）。
    # 任何失败都会走到上面的 raise，pending 不写归档/不写 md/不动断点，
    # 重试从头算 → 不会再出现「归档里有了、md 却没写」的半截状态。
    if affected:
        _rebuild_days(recs, affected, out_dir, order, formats or ["md"], on_log)
    if pending:
        with open(archive_path(), "a", encoding="utf-8") as fh:
            for rec in pending:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    # 断点：扫描完成时刻；last_rowid 仅保留兼容字段
    st.setdefault("accounts", {})[uin] = {
        "last_rowid": max(last_rowid, max_rowid),
        "last_scan_ts": int(time.time()),
    }
    _save_state(st)
    return {"new": new_cnt, "scanned": scanned, "days": sorted(affected)}


def _rebuild_days(recs: dict, dates: set, out_dir: Path, order: dict,
                  formats: list[str], on_log=None):
    out_dir.mkdir(parents=True, exist_ok=True)
    by_date: dict[str, list] = {}
    for r in recs.values():
        if not r.get("ts"):
            continue  # 归档里的脏行（缺时间戳）跳过，别让整次重建崩掉
        d = _fmt_ts(r["ts"])[0]
        if d in dates:
            by_date.setdefault(d, []).append(r)
    fmts = [f for f in (formats or ["md"]) if f in SUPPORTED_FORMATS]
    for d in sorted(dates):
        items = by_date.get(d) or []
        if not items:
            continue
        wrote = _write_day_outputs(out_dir, d, items, order, fmts)
        if on_log:
            try:
                on_log(f"写出 {d}：{len(items)} 条（{'/'.join(wrote) or '无'}）")
            except Exception:
                pass


def _sorted_items(items: list, order: dict) -> list:
    return sorted(items, key=lambda r: (order.get(int(r.get("grp", 0)), 99),
                                        r.get("ts", 0), r.get("rowid", 0)))


def _group_blocks(items: list) -> list:
    """按呈现顺序切成 [(grp, gname, [records]), ...]。"""
    blocks = []
    for r in items:
        grp = int(r.get("grp", 0))
        if not blocks or blocks[-1][0] != grp:
            blocks.append((grp, r.get("gname") or str(grp), []))
        blocks[-1][2].append(r)
    return blocks


def _clock(r) -> str:
    return time.strftime("%H:%M:%S", time.localtime(int(r["ts"])))


def _nick_of(r) -> str:
    return r.get("nick") or r.get("sender") or "未知"


def _write_day_outputs(out_dir: Path, date: str, items: list, order: dict,
                       formats: list[str]) -> list[str]:
    """按选中格式写一天的输出：md 放输出目录根；其它格式进各自子目录。"""
    items = _sorted_items(items, order)
    wrote = []
    if "md" in formats:
        _write_md(out_dir, date, items)
        wrote.append("md")
    if "txt" in formats:
        _write_txt(out_dir / "txt", date, items)
        wrote.append("txt")
    if "csv" in formats:
        _write_csv(out_dir / "csv", date, items)
        wrote.append("csv")
    if "jsonl" in formats:
        _write_jsonl(out_dir / "jsonl", date, items)
        wrote.append("jsonl")
    if "html" in formats:
        _write_html(out_dir / "html", date, items)
        wrote.append("html")
    if "xlsx" in formats and _write_xlsx(out_dir / "xlsx", date, items):
        wrote.append("xlsx")
    return wrote


def _write_md(out_dir: Path, date: str, items: list):
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{date}.md"
    lines = [
        f"# 群聊跑图提示词记录 · {date}\n",
        "> 自动记录，只收提示词，已去掉开头的 @ ｜ 排列：按群分组（群内按时间）  "
        f"｜ 本日 {len(items)} 条\n",
        "---\n",
    ]
    seq = 0
    last_grp = None
    for r in items:
        grp = int(r.get("grp", 0))
        gname = r.get("gname") or str(grp)
        if grp != last_grp:
            cnt = sum(1 for x in items if int(x.get("grp", 0)) == grp)
            lines.append(f"## {gname} · {cnt} 条\n")
            last_grp = grp
        seq += 1
        clock = _clock(r)
        fence = "````" if "```" in r["text"] else "```"
        lines.append(f"### {seq:02d} · {clock}\n")
        lines.append(
            f"- **发送者**：{_nick_of(r)}  \n"
            f"- **时间**：{date} {clock}  \n"
            f"- **群聊**：{gname}（{grp}）\n"
        )
        lines.append(f"{fence}text\n{r['text'].strip()}\n{fence}\n")
        lines.append("---\n")
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_txt(dirp: Path, date: str, items: list):
    dirp.mkdir(parents=True, exist_ok=True)
    lines = [
        "=" * 60,
        f"群聊跑图提示词记录 · {date}    共 {len(items)} 条",
        "自动记录，只收提示词，已去掉开头的 @ ｜ 按群分组（群内按时间）",
        "=" * 60,
        "",
    ]
    seq = 0
    for grp, gname, gitems in _group_blocks(items):
        lines.append(f"---------- {gname}（{grp}） · {len(gitems)} 条 ----------")
        lines.append("")
        for r in gitems:
            seq += 1
            lines.append(f"[{seq:02d}] {_clock(r)}  发送者：{_nick_of(r)}")
            lines.append("-" * 44)
            lines.append(r["text"].strip())
            lines.append("")
    (dirp / f"{date}.txt").write_text("\n".join(lines), encoding="utf-8")


def _write_csv(dirp: Path, date: str, items: list):
    import csv

    dirp.mkdir(parents=True, exist_ok=True)
    with open(dirp / f"{date}.csv", "w", encoding="utf-8-sig", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(["序号", "日期", "时间", "群名", "群号", "发送者", "提示词", "得分"])
        for i, r in enumerate(items, 1):
            wr.writerow([i, date, _clock(r), r.get("gname") or str(r.get("grp")),
                         int(r.get("grp", 0)), _nick_of(r), r["text"].strip(),
                         r.get("score", "")])


def _write_jsonl(dirp: Path, date: str, items: list):
    dirp.mkdir(parents=True, exist_ok=True)
    with open(dirp / f"{date}.jsonl", "w", encoding="utf-8") as fh:
        for i, r in enumerate(items, 1):
            rec = {
                "seq": i, "date": date, "time": _clock(r),
                "group": r.get("gname") or str(r.get("grp")),
                "group_id": int(r.get("grp", 0)),
                "sender": _nick_of(r), "sender_uid": r.get("sender", ""),
                "text": r["text"].strip(), "score": r.get("score", 0),
                "uin": r.get("uin", ""), "rowid": r.get("rowid", 0),
            }
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _write_xlsx(dirp: Path, date: str, items: list) -> bool:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except Exception:
        return False
    try:
        dirp.mkdir(parents=True, exist_ok=True)
        wb = Workbook()
        ws = wb.active
        ws.title = date
        headers = ["序号", "日期", "时间", "群名", "群号", "发送者", "提示词", "得分"]
        ws.append(headers)
        fill = PatternFill("solid", fgColor="2F5597")
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = fill
            c.alignment = Alignment(horizontal="center", vertical="center")
        for i, r in enumerate(items, 1):
            ws.append([i, date, _clock(r), r.get("gname") or str(r.get("grp")),
                       int(r.get("grp", 0)), _nick_of(r), r["text"].strip(),
                       r.get("score", 0)])
        widths = [6, 12, 10, 24, 14, 20, 90, 8]
        for idx, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(idx)].width = w
        for row in ws.iter_rows(min_row=2):
            row[6].alignment = Alignment(wrap_text=True, vertical="top")
            row[5].alignment = Alignment(vertical="top")
            row[2].alignment = Alignment(vertical="top")
        ws.freeze_panes = "A2"
        wb.save(dirp / f"{date}.xlsx")
        return True
    except Exception:
        return False


_HTML_TPL = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>群聊跑图提示词记录 · @@DATE@@</title>
<style>
:root{color-scheme:light dark}
*{box-sizing:border-box}
body{margin:0;background:#f4f6f9;color:#1f2329;font-family:"Microsoft YaHei UI","Segoe UI",sans-serif}
.wrap{max-width:980px;margin:0 auto;padding:24px 16px 60px}
h1{font-size:22px;margin:0 0 6px}
.sub{color:#6b7280;font-size:13px;margin-bottom:16px}
#q{width:100%;padding:10px 12px;border:1px solid #d7dce3;border-radius:10px;font-size:14px;outline:none}
#q:focus{border-color:#5b9cf5}
h2{font-size:16px;margin:26px 0 10px}
h2 small{color:#6b7280;font-weight:400}
.card{background:#fff;border:1px solid #e3e7ee;border-radius:12px;padding:12px 14px;margin:10px 0}
.meta{display:flex;gap:10px;align-items:center;font-size:12px;color:#6b7280;margin-bottom:8px}
.no{background:#eef3fb;color:#3f6fb5;border-radius:6px;padding:1px 6px;font-weight:600}
.nick{font-weight:600;color:#374151}
.copy{margin-left:auto;border:1px solid #d7dce3;background:#f8fafc;border-radius:6px;padding:2px 10px;font-size:12px;cursor:pointer;color:#374151}
.copy:hover{background:#eef3fb}
pre{white-space:pre-wrap;word-break:break-word;background:#f8fafc;border-radius:8px;padding:10px;margin:0;font:12.5px/1.65 Consolas,"Microsoft YaHei UI",monospace}
.hide{display:none}
@media (prefers-color-scheme:dark){
body{background:#14161a;color:#e6e8ec}#q{background:#1f2228;border-color:#343a44;color:#e6e8ec}
.card{background:#1c1f25;border-color:#2c313a}pre{background:#17191d}
h2 small,.sub,.meta{color:#8e97a5}.copy{background:#262b33;border-color:#343a44;color:#e6e8ec}
}
</style></head>
<body><div class="wrap">
<h1>群聊跑图提示词记录 · @@DATE@@</h1>
<div class="sub">自动记录，只收提示词，已去掉开头的 @ ｜ 按群分组（群内按时间） ｜ 本日 @@COUNT@@ 条 ｜ <span id="shown"></span></div>
<input id="q" placeholder="搜索提示词 / 发送者 / 群名…">
@@GROUPS@@
<div id="empty" class="sub" style="display:none;margin-top:20px">没有匹配的条目</div>
</div>
<script>
const q = document.getElementById('q');
const cards = Array.from(document.querySelectorAll('.card'));
function filt() {
  const v = q.value.trim().toLowerCase();
  let n = 0;
  cards.forEach(c => { const hit = !v || c.dataset.s.includes(v); c.classList.toggle('hide', !hit); if (hit) n++; });
  document.getElementById('shown').textContent = '显示 ' + n + ' / @@COUNT@@ 条';
  document.getElementById('empty').style.display = n ? 'none' : 'block';
}
q.addEventListener('input', filt); filt();
function copyText(btn) {
  const t = btn.closest('.card').querySelector('pre').innerText;
  const done = () => { const o = btn.textContent; btn.textContent = '已复制'; setTimeout(() => btn.textContent = o, 1000); };
  if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(t).then(done).catch(() => {}); }
  else { const ta = document.createElement('textarea'); ta.value = t; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove(); done(); }
}
</script></body></html>
"""


def _write_html(dirp: Path, date: str, items: list):
    import html as _html

    dirp.mkdir(parents=True, exist_ok=True)
    esc = _html.escape
    seq = 0
    parts = []
    for grp, gname, gitems in _group_blocks(items):
        cards = []
        for r in gitems:
            seq += 1
            nick = _nick_of(r)
            txt = r["text"].strip()
            search = (str(gname) + " " + str(nick) + " " + txt).lower()
            cards.append(
                f'<article class="card" data-s="{esc(search)}">'
                f'<div class="meta"><span class="no">{seq:02d}</span>'
                f'<time>{_clock(r)}</time><span class="nick">{esc(str(nick))}</span>'
                f'<button class="copy" onclick="copyText(this)">复制</button></div>'
                f'<pre>{esc(txt)}</pre></article>'
            )
        parts.append(
            f'<section><h2>{esc(str(gname))} <small>{len(gitems)} 条</small></h2>'
            + "".join(cards) + "</section>"
        )
    doc = (_HTML_TPL.replace("@@DATE@@", date)
           .replace("@@COUNT@@", str(len(items)))
           .replace("@@GROUPS@@", "\n".join(parts)))
    (dirp / f"{date}.html").write_text(doc, encoding="utf-8")
