"""Small Windows onboarding shell; all evidence still uses the rawmem ledger."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .config import default_global_config, ensure_capture_token, load_global_config, save_config
from .daemon import run_daemon
from .locking import FileLockTimeout, exclusive_file_lock

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "RawmemRecorder"


def app_home() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "rawmem"


def resources() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[2]


def desktop_command(state_dir: Path, *, background: bool = False, executable: Path | None = None) -> list[str]:
    if getattr(sys, "frozen", False):
        command = [str(executable or Path(sys.executable))]
    else:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        command = [str(pythonw if pythonw.exists() else Path(sys.executable)), "-m", "rawmem.desktop"]
    command += ["--state-dir", str(state_dir.resolve())]
    if background:
        command.append("--background")
    return command


def set_startup(enabled: bool, command: list[str]) -> None:
    if os.name != "nt":
        if enabled:
            raise RuntimeError("开机自启目前仅支持 Windows")
        return
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(command))
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def available_port() -> int:
    # A desktop installation is independent of an existing developer daemon.
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", 18765))
        except OSError:
            probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def prepare_config(folder: Path, *, startup: bool, port: int) -> dict:
    folder = folder.expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    import tempfile
    with tempfile.TemporaryFile(dir=folder) as probe:
        probe.write(b"rawmem storage check")
        probe.flush()
        os.fsync(probe.fileno())
    cfg = default_global_config()
    cfg["ledger"] = str(folder / "events.jsonl")
    cfg["desktop"] = {"configured": True, "startup": startup, "backfill": False}
    cfg["daemon"]["serve"]["port"] = port
    cfg["daemon"]["tailers"]["powershell_history"]["enabled"] = False
    cfg["daemon"]["tailers"]["deepseek_harness"]["enabled"] = True
    cfg["daemon"]["tailers"]["openclaw"]["enabled"] = True
    cfg["daemon"]["tailers"]["workbuddy"]["enabled"] = True
    cfg["daemon"]["tailers"]["kimi_code"]["enabled"] = True
    cfg["daemon"]["tailers"]["opencode"]["enabled"] = True
    cfg["daemon"]["tailers"]["cline"]["enabled"] = True
    ensure_capture_token(cfg)
    return cfg


def service_url(cfg: dict, path: str) -> str:
    return f'http://127.0.0.1:{int(cfg["daemon"]["serve"]["port"])}{path}'


def connected(cfg: dict) -> bool:
    try:
        request = Request(service_url(cfg, "/check"), headers={"X-Rawmem-Token": cfg["daemon"]["serve"]["token"]})
        with urlopen(request, timeout=0.5) as response:
            return json.load(response).get("authorized") is True
    except (OSError, ValueError, KeyError):
        return False


def install_files(root: Path) -> Path:
    """Keep startup independent of the original download location."""
    root.mkdir(parents=True, exist_ok=True)
    extension = root / "browser-extension"
    extension.mkdir(exist_ok=True)
    for name in ("manifest.json", "background.js", "options.js", "options.html"):
        shutil.copy2(resources() / "extension" / name, extension / name)
    executable = Path(sys.executable)
    if getattr(sys, "frozen", False):
        digest = hashlib.sha256(executable.read_bytes()).hexdigest()[:16]
        target = root / "app" / digest / "rawmem.exe"
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copy2(executable, target)
        executable = target
    return executable


def launch_worker(state_dir: Path, executable: Path | None = None) -> subprocess.Popen:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return subprocess.Popen(
        desktop_command(state_dir, background=True, executable=executable),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=flags,
    )


def install_shortcut(executable: Path, state_dir: Path) -> None:
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return
    directory = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    shortcut = directory / "rawmem.lnk"
    # Values travel as environment data, never as interpolated shell code.
    env = dict(os.environ, RAWMEM_LINK=str(shortcut), RAWMEM_APP=str(executable),
        RAWMEM_ARGS=subprocess.list2cmdline(["--state-dir", str(state_dir)]))
    script = "$ErrorActionPreference='Stop'; $shell=New-Object -ComObject WScript.Shell; $link=$shell.CreateShortcut($env:RAWMEM_LINK); $link.TargetPath=$env:RAWMEM_APP; $link.Arguments=$env:RAWMEM_ARGS; $link.Description='rawmem'; $link.Save()"
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env=env, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError("无法创建开始菜单入口，请检查用户目录权限")


def background_main(state_dir: Path) -> int:
    cfg_path = state_dir / "config.json"
    if not cfg_path.exists():
        return 1
    cfg = load_global_config(cfg_path)
    if not cfg.get("desktop", {}).get("configured"):
        return 1
    try:
        with exclusive_file_lock(state_dir / "desktop.lock", timeout_seconds=0):
            stop_file = state_dir / "stop-request"
            stop_file.unlink(missing_ok=True)
            return run_daemon(config=cfg, log_file=state_dir / "daemon.log", stop_requested=stop_file.exists)
    except FileLockTimeout:
        return 0


def run_ui(state_dir: Path) -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title("rawmem · 只做记录")
    root.geometry("680x560")
    root.minsize(660, 560)
    root.configure(bg="#f6f5f1")
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("TFrame", background="#f6f5f1")
    style.configure("TLabel", background="#f6f5f1", foreground="#263b32", font=("Microsoft YaHei UI", 11))
    style.configure("TCheckbutton", background="#f6f5f1", font=("Microsoft YaHei UI", 11))
    style.configure("TButton", font=("Microsoft YaHei UI", 10), padding=(14, 9))
    style.configure("Title.TLabel", font=("Microsoft YaHei UI", 24, "bold"))
    panel = ttk.Frame(root, padding=30)
    panel.pack(fill="both", expand=True)
    ttk.Label(panel, text="现在留下，以后再用。", style="Title.TLabel").pack(anchor="w")
    ttk.Label(panel, text="原始文字保存在你的电脑里，不上传、不总结。", wraplength=560).pack(anchor="w", pady=(8, 22))
    cfg_path = state_dir / "config.json"
    try:
        cfg = load_global_config(cfg_path)
    except (OSError, ValueError) as exc:
        messagebox.showerror("无法读取设置", str(exc))
        root.destroy()
        return 1
    configured = bool(cfg.get("desktop", {}).get("configured"))
    folder = tk.StringVar(value=str(Path(cfg["ledger"]).parent if configured else Path.home() / "Documents" / "rawmem"))
    startup = tk.BooleanVar(value=cfg.get("desktop", {}).get("startup", True))
    status = tk.StringVar(value="选择保存位置，确认后开始记录。")
    ttk.Label(panel, text="保存位置").pack(anchor="w")
    row = ttk.Frame(panel)
    row.pack(fill="x", pady=(6, 14))
    location = ttk.Entry(row, textvariable=folder, font=("Microsoft YaHei UI", 10))
    location.pack(side="left", fill="x", expand=True, ipady=7)

    def browse() -> None:
        chosen = filedialog.askdirectory(title="选择记录保存位置", initialdir=folder.get())
        if chosen:
            folder.set(chosen)

    choose = ttk.Button(row, text="选择文件夹", command=browse)
    choose.pack(side="left", padx=(8, 0))
    ttk.Checkbutton(panel, text="开机后自动开始记录", variable=startup).pack(anchor="w")
    ttk.Label(panel, text="点击开始即允许记录 Codex、Claude Code、Cursor、DeepSeek Harness、WorkBuddy、OpenClaw、Kimi Code、OpenCode 和 Cline 的新增本地会话记录。未安装的工具会自动跳过。", wraplength=550).pack(anchor="w", pady=(15, 5))
    ttk.Label(panel, text="从现在开始记录，不导入旧历史。网页仅在点击插件时保存。", wraplength=550).pack(anchor="w")
    ttk.Label(panel, textvariable=status, wraplength=550).pack(anchor="w", pady=(18, 10))
    buttons = ttk.Frame(panel)
    buttons.pack(fill="x")
    executable: Path | None = None
    worker: subprocess.Popen | None = None

    def lock_folder() -> None:
        location.configure(state="readonly")
        choose.configure(state="disabled")

    def wait_ready(deadline: float) -> None:
        if connected(cfg):
            status.set("正在记录。关闭此窗口后仍会继续。")
            start_button.configure(state="normal", text="保存设置 / 继续记录")
            browser_button.configure(state="normal")
            stop_button.configure(state="normal")
        elif (worker is not None and worker.poll() is not None) or time.monotonic() > deadline:
            status.set("后台未能启动，请检查保存位置或本机端口是否可用。")
            start_button.configure(state="normal")
        else:
            root.after(500, lambda: wait_ready(deadline))

    def start() -> None:
        nonlocal cfg, configured, executable, worker
        try:
            if not folder.get().strip():
                raise ValueError("请选择保存位置")
            if not configured:
                cfg = prepare_config(Path(folder.get()), startup=startup.get(), port=available_port())
            executable = install_files(state_dir.parent)
            install_shortcut(executable, state_dir)
            set_startup(startup.get(), desktop_command(state_dir, background=True, executable=executable))
            cfg["desktop"]["startup"] = startup.get()
            save_config(cfg_path, cfg)
            configured = True
            lock_folder()
            start_button.configure(state="disabled")
            status.set("正在启动记录…")
            if not connected(cfg):
                worker = launch_worker(state_dir, executable)
            wait_ready(time.monotonic() + 30)
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror("未能开始记录", str(exc))
            status.set("未完成，请检查设置后重试。")
            start_button.configure(state="normal")

    def browser_setup() -> None:
        if not connected(cfg):
            messagebox.showinfo("请先开始记录", "本机记录服务尚未连接，请点击继续记录。")
            return
        extension = state_dir.parent / "browser-extension"
        if os.name == "nt":
            os.startfile(str(extension))
        fragment = urlencode({"rawmem_token": cfg["daemon"]["serve"]["token"]})
        webbrowser.open(service_url(cfg, "/connect") + "#" + fragment)

    def stop() -> None:
        (state_dir / "stop-request").touch()
        status.set("正在停止记录…")
        stop_button.configure(state="disabled")
        browser_button.configure(state="disabled")
        start_button.configure(state="disabled")
        wait_stopped(time.monotonic() + 30)

    def wait_stopped(deadline: float) -> None:
        if not connected(cfg):
            status.set("已停止记录。" + ("下次开机会自动开始。" if startup.get() else ""))
            start_button.configure(state="normal")
        elif time.monotonic() > deadline:
            status.set("正在等待本批内容写入完成，稍后可重新打开检查。")
            root.after(1000, lambda: wait_stopped(time.monotonic() + 30))
        else:
            root.after(500, lambda: wait_stopped(deadline))

    start_button = ttk.Button(buttons, text="开始记录", command=start)
    start_button.pack(side="left")
    browser_button = ttk.Button(buttons, text="安装 / 连接浏览器插件", command=browser_setup, state="disabled")
    browser_button.pack(side="left", padx=8)
    stop_button = ttk.Button(buttons, text="停止记录", command=stop, state="disabled")
    stop_button.pack(side="left")
    if configured:
        lock_folder()
        start_button.configure(text="保存设置 / 继续记录")
        if connected(cfg):
            status.set("正在记录。关闭此窗口后仍会继续。")
            browser_button.configure(state="normal")
            stop_button.configure(state="normal")
        else:
            status.set("尚未运行，点击继续记录。")

    def refresh_health() -> None:
        if configured and connected(cfg):
            try:
                report = json.loads((state_dir / "daemon-status.json").read_text(encoding="utf-8"))
                tasks = report.get("tasks", [])
                values = tasks.values() if isinstance(tasks, dict) else tasks
                failures = [task.get("name", "来源") for task in values if task.get("last_error")]
                if failures:
                    status.set("部分来源记录失败：" + "、".join(failures) + "。请检查保存位置和日志。")
            except (OSError, ValueError, TypeError):
                pass
        root.after(5000, refresh_health)

    root.after(5000, refresh_health)
    root.mainloop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="rawmem Windows recorder")
    parser.add_argument("--state-dir", type=Path, default=app_home() / "state")
    parser.add_argument("--background", action="store_true")
    args = parser.parse_args(argv)
    state_dir = args.state_dir.expanduser().resolve()
    os.environ["RAWMEM_HOME"] = str(state_dir)
    if args.background:
        return background_main(state_dir)
    return run_ui(state_dir)


if __name__ == "__main__":
    raise SystemExit(main())
