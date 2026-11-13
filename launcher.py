"""Точка входа для сборки PPTable.exe (PyInstaller).

Exe собран без консоли: необработанная ошибка показала бы окно с трассировкой
(в том числе при запуске из планировщика). Поэтому ловим всё и пишем в logs/crash.log.
"""
import datetime
import sys
import traceback


def _crash_log() -> None:
    from pptable.setup_wizard import app_dir
    path = app_dir() / "logs" / "crash.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"\n=== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} {' '.join(sys.argv[1:])}\n")
            traceback.print_exc(file=f)
    except OSError:
        pass
    if sys.stdout is not None:      # интерактивный режим — покажем и на экране
        traceback.print_exc(file=sys.stdout)


if __name__ == "__main__":
    try:
        from pptable.__main__ import main
        code = main()
    except SystemExit as e:
        if isinstance(e.code, str):
            if sys.stdout is not None:
                print(e.code)
            code = 1
        else:
            code = e.code or 0
    except BaseException:
        _crash_log()
        code = 1
    sys.exit(code)
