from .single_instance import launch


def run():
    from .main import _run_gui
    return _run_gui()


raise SystemExit(launch(run))
