"""Задача в Планировщике задач Windows: запуск `PPTable.exe run` каждые N минут.

Запуск от текущего пользователя и только когда он вошёл в систему: так у задачи есть
доступ к сетевой папке \\\\192.168.2.99 с его учётными данными, а пароль хранить не нужно.
После перезагрузки задача продолжает работать сама, как только пользователь войдёт.
"""
from __future__ import annotations

import datetime as dt
import getpass
import os
import subprocess
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

TASK_NAME = "PPTable"


def current_user() -> str:
    dom = os.environ.get("USERDOMAIN")
    user = os.environ.get("USERNAME") or getpass.getuser()
    return f"{dom}\\{user}" if dom else user


def task_xml(command: str, arguments: str, workdir: str, interval_min: int, user: str,
             start: dt.datetime | None = None) -> str:
    start = (start or dt.datetime.now()).replace(microsecond=0)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>PPTable: заказы WB/Ozon FBS -> Google-таблица, копирование макетов, автосборка Ozon</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition>
        <Interval>PT{int(interval_min)}M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>{start.isoformat()}</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{escape(user)}</UserId>
      <Delay>PT1M</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT30M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, encoding="cp866", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def register(command: str, arguments: str, workdir: str, interval_min: int,
             name: str = TASK_NAME) -> tuple[bool, str]:
    xml = task_xml(command, arguments, workdir, interval_min, current_user())
    fd, path = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    try:
        Path(path).write_text(xml, encoding="utf-16")
        r = _schtasks("/Create", "/TN", name, "/XML", path, "/F")
    finally:
        os.unlink(path)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def unregister(name: str = TASK_NAME) -> tuple[bool, str]:
    r = _schtasks("/Delete", "/TN", name, "/F")
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def run_now(name: str = TASK_NAME) -> tuple[bool, str]:
    r = _schtasks("/Run", "/TN", name)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def status(name: str = TASK_NAME) -> str | None:
    """Текст статуса задачи или None, если задачи нет."""
    r = _schtasks("/Query", "/TN", name, "/V", "/FO", "LIST")
    if r.returncode != 0:
        return None
    keep = ("Состояние", "Status", "Время следующего запуска", "Next Run Time", "Время прошлого запуска",
            "Last Run Time", "Прошлый результат", "Last Result", "Задача для выполнения", "Task To Run")
    lines = [" ".join(line.split()) for line in r.stdout.splitlines() if line.strip().startswith(keep)]
    lines = list(dict.fromkeys(lines))   # у задачи два триггера — schtasks дублирует строки
    return "\n".join(line for line in lines if "1999" not in line and "267011" not in line)  # «ещё не запускалась»
