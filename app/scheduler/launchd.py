from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path
from typing import Any, Callable

DAILY_LABEL = "com.twstock.postmarket.daily"
MARGIN_LABEL = "com.twstock.postmarket.margin"
WEB_LABEL = "com.twstock.postmarket.web"

SCHEDULE_META = [
    (DAILY_LABEL, "週一～五 17:00（與 17:30 自動補救）盤後完整管線"),
    (MARGIN_LABEL, "週一～五 21:00 上市融資餘額與維持率補齊"),
    (WEB_LABEL, "登入自動常駐啟動網頁後台 (127.0.0.1:8000)"),
]


def _default_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def _default_runner(cmd: list[str]) -> None:
    subprocess.run(cmd, check=False, capture_output=True)


def build_daily_plist(python_bin: Path, project_dir: Path) -> dict[str, Any]:
    logs_dir = project_dir / "logs"
    intervals = [
        {"Weekday": wd, "Hour": 17, "Minute": minute}
        for wd in range(1, 6)
        for minute in (0, 30)
    ]
    return {
        "Label": DAILY_LABEL,
        "ProgramArguments": [str(python_bin), "-m", "app.cli", "run-postmarket", "--scheduled"],
        "WorkingDirectory": str(project_dir),
        "StartCalendarInterval": intervals,
        "StandardOutPath": str(logs_dir / "launchd-daily.out.log"),
        "StandardErrorPath": str(logs_dir / "launchd-daily.err.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", "TZ": "Asia/Taipei"},
    }


def build_margin_plist(python_bin: Path, project_dir: Path) -> dict[str, Any]:
    logs_dir = project_dir / "logs"
    intervals = [{"Weekday": wd, "Hour": 21, "Minute": 0} for wd in range(1, 6)]
    return {
        "Label": MARGIN_LABEL,
        "ProgramArguments": [str(python_bin), "-m", "app.cli", "run-margin", "--scheduled"],
        "WorkingDirectory": str(project_dir),
        "StartCalendarInterval": intervals,
        "StandardOutPath": str(logs_dir / "launchd-margin.out.log"),
        "StandardErrorPath": str(logs_dir / "launchd-margin.err.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", "TZ": "Asia/Taipei"},
    }


def build_web_plist(python_bin: Path, project_dir: Path) -> dict[str, Any]:
    logs_dir = project_dir / "logs"
    return {
        "Label": WEB_LABEL,
        "ProgramArguments": [str(python_bin), "-m", "app.cli", "serve"],
        "WorkingDirectory": str(project_dir),
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(logs_dir / "launchd-web.out.log"),
        "StandardErrorPath": str(logs_dir / "launchd-web.err.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", "TZ": "Asia/Taipei"},
    }


def install_schedules(
    project_dir: Path,
    python_bin: Path,
    with_web: bool = False,
    launch_agents_dir: Path | None = None,
    runner: Callable[[list[str]], Any] | None = None,
) -> list[Path]:
    agents_dir = launch_agents_dir or _default_agents_dir()
    agents_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "logs").mkdir(parents=True, exist_ok=True)
    exec_cmd = runner or _default_runner

    plists: list[tuple[str, dict[str, Any]]] = [
        (DAILY_LABEL, build_daily_plist(python_bin, project_dir)),
        (MARGIN_LABEL, build_margin_plist(python_bin, project_dir)),
    ]
    if with_web:
        plists.append((WEB_LABEL, build_web_plist(python_bin, project_dir)))

    written: list[Path] = []
    for label, content in plists:
        plist_path = agents_dir / f"{label}.plist"
        if plist_path.exists():
            exec_cmd(["launchctl", "unload", str(plist_path)])
        with plist_path.open("wb") as f:
            plistlib.dump(content, f)
        exec_cmd(["launchctl", "load", str(plist_path)])
        written.append(plist_path)
    return written


def uninstall_schedules(
    launch_agents_dir: Path | None = None,
    runner: Callable[[list[str]], Any] | None = None,
) -> list[str]:
    agents_dir = launch_agents_dir or _default_agents_dir()
    exec_cmd = runner or _default_runner
    removed: list[str] = []
    for label, _ in SCHEDULE_META:
        plist_path = agents_dir / f"{label}.plist"
        if plist_path.exists():
            exec_cmd(["launchctl", "unload", str(plist_path)])
            plist_path.unlink()
            removed.append(label)
    return removed


def get_schedule_status(launch_agents_dir: Path | None = None) -> list[dict[str, Any]]:
    agents_dir = launch_agents_dir or _default_agents_dir()
    items: list[dict[str, Any]] = []
    for label, desc in SCHEDULE_META:
        plist_path = agents_dir / f"{label}.plist"
        items.append(
            {
                "label": label,
                "description": desc,
                "plist_path": str(plist_path),
                "installed": plist_path.exists(),
            }
        )
    return items
