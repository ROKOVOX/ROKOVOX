"""Windowed PyInstaller entry point with persistent startup diagnostics."""

from __future__ import annotations

import logging
import sys
import traceback


_RETIRED_CHECKS = frozenset({
    "--ssl-check", "--cast-check", "--smoke", "--u02-startup-check", "--runtime-startup-check",
})


def main() -> int:
    if _RETIRED_CHECKS.intersection(sys.argv[1:]):
        return 2  # Do not open the normal GUI or bind user data for an obsolete check.
    from desktop_app.single_instance import launch
    return launch(_run)


def _run() -> int:
    try:
        # Resolve the data binding only after taking the shared application lock.
        import os
        from desktop_app.managed_program import PROGRAM_ENV, read_json, startup_callback
        from desktop_app.paths import APP_ROOT, LOGS, USER_ROOT, prepare_portable_data
        from desktop_app.personal_store import ISOLATED_CHECKS, validate_store

        on_ready = None
        if not ISOLATED_CHECKS.intersection(sys.argv[1:]):
            info_path = APP_ROOT/'BUILD_INFO.json'
            try:
                info = read_json(info_path)
            except (OSError, ValueError):
                if PROGRAM_ENV in os.environ:
                    raise
                info = {}
            if PROGRAM_ENV in os.environ or isinstance(info, dict) and info.get('managed_program') is True:
                if PROGRAM_ENV not in os.environ or USER_ROOT == APP_ROOT:
                    raise ValueError('managed_program_requires_shortcut')
                on_ready = startup_callback(APP_ROOT, USER_ROOT, validate_store(USER_ROOT), os.environ)

        LOGS.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=LOGS / "live-dub.log", level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
        logging.info("Live Dub starting")
        prepare_portable_data()
        if '--character-dialog-check' in sys.argv:
            from desktop_app.character_dialog_check import run
            code = run()
            if code == 0 and '--managed-health-check' in sys.argv:
                info = read_json(APP_ROOT/'BUILD_INFO.json')
                if info.get('managed_program') is not True:
                    return 1
                (LOGS/'managed-health.txt').write_text(info['source_commit'], encoding='utf-8')
            return code
        if '--tempo-check' in sys.argv:
            import json,threading
            from desktop_app.streaming_tempo import WarmTempo
            from desktop_app.paths import ffmpeg_executable
            stop=threading.Event();warm=WarmTempo(ffmpeg_executable,stop)
            passed=warm.ready.wait(3);stop.set();warm.close()
            (LOGS/'tempo-check.json').write_text(json.dumps({'passed':passed,'api_calls':0,'warm_thread_closed':not warm.thread.is_alive()}),encoding='utf-8')
            return 0 if passed else 1
        if "--video-check" in sys.argv:
            from pathlib import Path
            from tempfile import TemporaryDirectory
            import threading
            from live_e2e.game_profile import UNCONFIGURED
            from desktop_app.session import active_game_profile, read_config, run_session
            profile = active_game_profile()
            if profile.game_id == UNCONFIGURED:
                return 2
            config = read_config(profile)
            index = sys.argv.index("--video-check")
            config.update(video_file=sys.argv[index+1], cache_only=True, dry_run=False)
            with TemporaryDirectory() as directory:
                run_session(config, threading.Event(), lambda item: logging.info("%s", item),
                            config_path=Path(directory) / 'config.json', game_profile=profile)
            return 0
        from desktop_app.main import _run_gui
        return _run_gui(on_ready=on_ready) if on_ready is not None else _run_gui()
    except BaseException:
        detail = traceback.format_exc()
        logging.critical("Fatal startup error\n%s", detail)
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox
            from desktop_app.ui_language import install_ui_language
            app = QApplication.instance() or QApplication([])
            install_ui_language(app)
            QMessageBox.critical(None, "ROKOVOX — ошибка запуска",
                                 "Не удалось запустить ROKOVOX. Проверьте доступ к каталогу данных и logs/live-dub.log.")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
