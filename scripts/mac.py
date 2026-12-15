"""Local Mac AutoCAD bridge. All GUI actions target the random scratch name."""

import ctypes as ct
import fcntl
import os
import shutil
import subprocess
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep

BUNDLE = "com.autodesk.AutoCAD2026"
HERE = Path(__file__).resolve().parent
APP = Path("/Applications/Autodesk/AutoCAD 2026/AutoCAD 2026.app")


def stage_folder():
    # Reuse an existing local staging directory when available. No MCP required.
    existing = Path.home() / ".acmcp" / "stages"
    if existing.is_dir():
        return existing
    return Path.home() / "Library" / "Caches" / "cad-to-pdf" / "stages"


def osa(source, *args, timeout=8):
    try:
        p = subprocess.run(
            ["/usr/bin/osascript", "-", *map(str, args)],
            input=source,
            check=False,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("AutoCAD 窗口暂未响应，请检查是否有对话框。") from None
    if p.returncode:
        msg = p.stderr.strip()
        if "-1719" in msg or "-1743" in msg or "辅助" in msg or "assistive" in msg:
            raise RuntimeError(
                "请在「系统设置 → 隐私与安全性 → 辅助功能」允许启动工具的应用，并允许它控制「系统事件」。再重新运行。"
            )
        raise RuntimeError(msg[:450])
    return p.stdout.rstrip("\n")


STATE = r"""
on run argv
  set targetName to item 1 of argv
  tell application "System Events"
    if not (exists process "AutoCAD") then return "opening"
    tell process "AutoCAD"
      if (count of windows) is 0 then return "opening"
      set w to window 1
      set windowTitle to name of w as text
      set sr to subrole of w
      if sr is in {"AXDialog", "AXSystemDialog"} or windowTitle contains "未找到" or windowTitle contains "外来 DWG" or windowTitle contains "未解析" or windowTitle contains "不支持的对象" or windowTitle contains "代理信息" or windowTitle contains "Foreign DWG" or windowTitle contains "Unresolved" or windowTitle contains "Unsupported Objects" or windowTitle contains "Proxy Information" then
        set bs to name of every button of w
        set info to windowTitle & " " & ((value of every static text of w) as text)
        repeat with rule in {{"未找到字体","替换"},{"Font Not Found","Replace"},{"不支持的对象","确定"},{"Unsupported Objects","OK"},{"代理信息","确定"},{"Proxy Information","OK"},{"未找到参照","忽略未解决的参照文件"},{"未解析的参照","忽略未解决的参照文件"},{"Unresolved Reference","Ignore unresolved reference files"},{"外来 DWG 文件","继续打开 DWG 文件"},{"Foreign DWG","Continue opening DWG file"}}
          if info contains item 1 of rule and (item 2 of rule) is in bs then
            set b to item 2 of rule
            click button b of w
            return "notice " & item 1 of rule
          end if
        end repeat
        return "dialog " & windowTitle
      end if
      if sr is "AXUnknown" and (count of windows) > 1 then
        if (subrole of window 2) is in {"AXStandardWindow","AXDocumentWindow"} then set windowTitle to name of window 2 as text
      end if
      if windowTitle contains targetName then return "ready"
      return "opening"
    end tell
  end tell
end run
"""
GUARD = r"""
on isCurrent(nameExpected)
  tell application "System Events" to tell process "AutoCAD"
    if (count of windows) is 0 then return false
    if (count of sheets of window 1) > 0 then return false
    repeat with w in windows
      set sr to subrole of w
      if sr is in {"AXDocumentWindow","AXStandardWindow"} then
        return ((name of w as text) contains nameExpected)
      end if
      if sr is not "AXUnknown" then return false
    end repeat
    return false
  end tell
end isCurrent
"""
INJECT = (
    GUARD
    + r"""
on run argv
  set fileName to item 1 of argv
  set cmd to item 2 of argv
  tell application "System Events" to tell process "AutoCAD"
    if not (my isCurrent(fileName)) then return "not-ready"
    set frontmost to true
    delay 0.25
    if not frontmost or not (my isCurrent(fileName)) then return "not-ready"
    key code 53
    delay 0.16
    if not frontmost or not (my isCurrent(fileName)) then return "not-ready"
    keystroke cmd
    delay 0.22
    if not frontmost or not (my isCurrent(fileName)) then return "not-ready"
    key code 36
    return "sent"
  end tell
end run
"""
)
CLOSE = (
    GUARD
    + r"""
on run argv
  set nm to item 1 of argv
  tell application "System Events" to tell process "AutoCAD"
    if (count of windows) is 0 then return "skip"
    if not (my isCurrent(nm)) then return "skip " & ((subrole of every window) as text)
    set frontmost to true
    delay 0.2
    if not frontmost or not (my isCurrent(nm)) then return "skip"
    if exists menu item "关闭" of menu "文件" of menu bar 1 then
      click menu item "关闭" of menu "文件" of menu bar 1
    else
      click menu item "Close" of menu "File" of menu bar 1
    end if
    delay 0.8
    if (count of windows) is 0 then return "closed"
    set w to window 1
    if (subrole of w) is in {"AXDialog","AXSystemDialog"} then
      set info to ((value of every static text of w) as text)
      if info contains nm then
        repeat with b in {"不保存","Don't Save","Don’t Save","否","No"}
          if (b as text) is in (name of every button of w) then
            click button (b as text) of w
            delay 0.5
            exit repeat
          end if
        end repeat
      end if
    end if
    if (name of windows as text) contains nm then return "skip"
    return "closed"
  end tell
end run
"""
)


@contextmanager
def ascii_input():
    """Select an enabled ASCII layout for the single load command, restore it after."""
    carbon = ct.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    cf = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    ptr = ct.c_void_p
    for f in [
        carbon.TISCopyCurrentKeyboardInputSource,
        carbon.TISCopyCurrentASCIICapableKeyboardLayoutInputSource,
    ]:
        f.restype = ptr
    carbon.TISSelectInputSource.argtypes = [ptr]
    carbon.TISSelectInputSource.restype = ct.c_int32
    cf.CFRelease.argtypes = [ptr]
    old = carbon.TISCopyCurrentKeyboardInputSource()
    key = carbon.TISCopyCurrentASCIICapableKeyboardLayoutInputSource()
    try:
        if key and old and old != key:
            carbon.TISSelectInputSource(key)
            sleep(0.22)
        yield
    finally:
        if key and old and old != key:
            carbon.TISSelectInputSource(old)
        if key:
            cf.CFRelease(key)
        if old:
            cf.CFRelease(old)


def start(dwg, log):
    existing = osa("""tell application "System Events"
        if exists process "AutoCAD" then
          tell process "AutoCAD"
            if (count of windows)>0 then
              if (subrole of window 1) is in {"AXDialog", "AXSystemDialog"} then return "busy"
              if (count of sheets of window 1)>0 then return "busy"
            end if
          end tell
        end if
        return "ok"
    end tell""")
    if existing == "busy":
        raise RuntimeError("AutoCAD 有未处理的对话框，请先处理再运行。")
    subprocess.run(["/usr/bin/open", "-b", BUNDLE, str(dwg)], timeout=12, check=True)
    start_time = monotonic()
    seen = set()
    while monotonic() - start_time < 85:
        try:
            status = osa(STATE, dwg.name, timeout=5)
        except RuntimeError as e:
            if "暂未响应" in str(e):
                continue
            raise
        if status == "ready":
            sleep(0.9)
            return
        if status.startswith("notice"):
            if status not in seen:
                log("AutoCAD 打开提示 · " + status[7:])
            seen.add(status)
            sleep(0.6)
        elif status.startswith("dialog") and status not in seen:
            log("请处理 AutoCAD 弹窗 · " + status[7:])
            seen.add(status)
        sleep(0.32)
    raise RuntimeError("未打开工作副本，请查看 AutoCAD 的启动窗口或弹窗。")


def trigger(dwg, stage, progress, log):
    # The path and command are composed exclusively from a random ASCII filename.
    rel = stage.relative_to(Path.home()).as_posix()
    cmd = '(load(strcat(getenv"HOME")"/' + rel + '"))'
    for attempt in range(2):
        if progress.exists():
            return
        if attempt:
            log("没有收到启动回执，正在重试一次")
        with ascii_input():
            sent = osa(INJECT, dwg.name, cmd)
            if sent != "sent":
                if attempt:
                    raise RuntimeError("当前窗口不是工作副本，已停止输入。")
                sleep(0.6)
                continue
            sleep(0.16)
        for _ in range(38):
            if progress.exists():
                return
            sleep(0.1)
        # Never dismiss a load/security prompt. A retry must target the same document.
        if (
            osa(
                GUARD
                + "\n on run argv\n return my isCurrent(item 1 of argv)\n end run",
                dwg.name,
            )
            != "true"
        ):
            log("AutoCAD 正在等待操作。请检查弹窗并核对本次脚本 · " + str(stage))
            for _ in range(600):
                if progress.exists():
                    return
                sleep(0.1)
            break
    raise RuntimeError("未收到 AutoCAD 回执。请检查辅助功能、输入法和脚本加载提示。")


def write_plan(base, rows):
    data = [str(len(rows))]
    for item in rows:
        x, y, u, v = (round(d, 5) for d in item["box"])
        # Keep a stable, scale-relative margin through tiny CAD rounding changes.
        pad = float(f"{min(u - x, v - y) * 0.0002:.1g}")
        data.extend(f"{c:.4f}" for c in (x - pad, y - pad, u + pad, v + pad))
    (base / "plan.tmp").write_text("\n".join(data) + "\n", encoding="ascii")
    (base / "plan.tmp").replace(base / "plan")


@contextmanager
def session(path, log):
    if not APP.is_dir():
        raise RuntimeError("需要本机 AutoCAD 2026。")
    stage_dir = stage_folder()
    stage_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        stage_dir.is_symlink()
        or stage_dir.stat().st_uid != os.getuid()
        or stage_dir.stat().st_mode & 0o022
    ):
        raise RuntimeError("请使用本人拥有且其他人不可写的脚本目录 · " + str(stage_dir))
    lock = os.open(stage_dir, os.O_RDONLY)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("已有出图任务运行，请等待它完成。")
        token = "bp" + uuid.uuid4().hex[:14]
        base = Path(tempfile.mkdtemp(dir="/private/tmp", prefix=token + "-"))
        dwg = base / (token + ".dwg")
        stage = stage_dir / (token + ".lsp")
        closed = False
        opened = False
        attempted = False
        own_stage = False
        progress = base / "progress"
        try:
            shutil.copyfile(path, dwg)
            code = (
                (HERE / "plot.lsp")
                .read_text()
                .replace("@@ROOT@@", str(base))
                .replace("@@TARGET@@", dwg.name)
            )
            with stage.open("xb") as f:
                own_stage = True
                f.write(code.encode("gb18030"))
            log("正在用 AutoCAD 打开副本")
            attempted = True
            start(dwg, log)
            opened = True
            log("工作副本已打开，正在读取图框")
            trigger(dwg, stage, progress, log)
            yield base
        finally:
            if own_stage:
                stage.unlink(missing_ok=True)
            if progress.exists() and not (base / "plan").exists():
                write_plan(base, [])
            if opened:
                try:
                    for _ in range(18):
                        if not progress.exists() or (
                            progress.read_text().splitlines() or [""]
                        )[-1].startswith(("done", "ERROR")):
                            break
                        sleep(0.15)
                    else:
                        raise RuntimeError("AutoCAD 仍在运行")
                    # Plot progress can remain frontmost briefly after the native plot returns.
                    for delay in (0.55, 0.85, 1.15, 1.75):
                        sleep(delay)
                        result = osa(CLOSE, dwg.name)
                        if os.getenv("CADPDF_DEBUG"):
                            log("close " + result)
                        if result == "closed":
                            closed = True
                            break
                except (
                    RuntimeError,
                    OSError,
                    ValueError,
                    subprocess.SubprocessError,
                ) as exc:
                    log("未关闭副本 · " + str(exc)[:110])
            if closed or not attempted:
                shutil.rmtree(base, ignore_errors=True)
            else:
                log(f"保留临时副本，未关闭其他窗口 · {base}")
    finally:
        os.close(lock)
