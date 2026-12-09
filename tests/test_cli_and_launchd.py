import plistlib
from pathlib import Path

from app.cli import build_parser
from app.scheduler.launchd import (
    build_daily_plist,
    build_margin_plist,
    build_web_plist,
    get_schedule_status,
    install_schedules,
    uninstall_schedules,
)


def test_launchd_plist_intervals_and_install_uninstall(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    py = proj / ".venv/bin/python"

    daily = build_daily_plist(py, proj)
    intervals = daily["StartCalendarInterval"]
    assert len(intervals) == 10
    assert {"Weekday": 1, "Hour": 17, "Minute": 0} in intervals
    assert {"Weekday": 5, "Hour": 17, "Minute": 30} in intervals
    assert "--scheduled" in daily["ProgramArguments"]

    margin = build_margin_plist(py, proj)
    assert len(margin["StartCalendarInterval"]) == 5
    assert {"Weekday": 3, "Hour": 21, "Minute": 0} in margin["StartCalendarInterval"]

    web = build_web_plist(py, proj)
    assert web["RunAtLoad"] is True
    assert web["KeepAlive"] is True

    agents_dir = tmp_path / "LaunchAgents"
    called_cmds: list[list[str]] = []
    written = install_schedules(
        proj,
        py,
        with_web=True,
        launch_agents_dir=agents_dir,
        runner=lambda cmd: called_cmds.append(cmd),
    )
    assert len(written) == 3
    parsed = plistlib.loads(written[0].read_bytes())
    assert parsed["Label"] == "com.twstock.postmarket.daily"

    status = get_schedule_status(launch_agents_dir=agents_dir)
    assert len(status) == 3
    assert all(item["installed"] for item in status)

    removed = uninstall_schedules(
        launch_agents_dir=agents_dir,
        runner=lambda cmd: called_cmds.append(cmd),
    )
    assert len(removed) == 3
    assert not any(item["installed"] for item in get_schedule_status(launch_agents_dir=agents_dir))


def test_cli_parser_arguments():
    parser = build_parser()
    args = parser.parse_args(["run-postmarket", "--date", "20261204", "--force", "--notify"])
    assert args.command == "run-postmarket"
    assert args.date == "20261204"
    assert args.force is True
    assert args.notify is True

    args_no_notify = parser.parse_args(["run-postmarket", "--no-notify"])
    assert args_no_notify.notify is False

    args_sched = parser.parse_args(["schedule", "install", "--with-web"])
    assert args_sched.command == "schedule"
    assert args_sched.action == "install"
    assert args_sched.with_web is True
