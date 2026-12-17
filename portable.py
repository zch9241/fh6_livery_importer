"""Windows bundle entry point. Dispatch workers before importing the app."""
import multiprocessing
import sys
from pathlib import Path


def smoke_test():
    import tkinter
    from concurrent.futures import ProcessPoolExecutor

    import livery_app
    import livery_picker
    import review_liveries
    import wheel_frames
    import wheel_navigator_overlay
    from livery_paths import PROJECT_ROOT
    from livery_preview.wheels import stock_wheels

    tkinter.Tcl().eval("info patchlevel")
    if PROJECT_ROOT != Path(sys.executable).resolve().parent:
        raise RuntimeError("Unexpected data directory")
    collector, digest, _ = next(wheel_frames.collector_candidates())
    if collector != PROJECT_ROOT / "tools" / wheel_frames.TRIAL_EXE:
        raise RuntimeError("Missing bundled frame collector")
    wheel_frames.verify_collector(collector, digest)
    if not stock_wheels("TOY_Scallop_26"):
        raise RuntimeError("Missing or invalid stock wheel catalogue")
    home_assets = (livery_app.HOME_UI / filename for filename, _ in livery_app.ASSETS.values())
    for asset in (*home_assets, review_liveries.UI_DIRECTORY / "index.html",
                  review_liveries.MATERIAL_DIRECTORY / "ui.js"):
        if not asset.read_bytes():
            raise RuntimeError(f"Empty asset: {asset}")
    with ProcessPoolExecutor(max_workers=1) as pool:
        if pool.submit(sum, [1, 2]).result(timeout=20) != 3:
            raise RuntimeError("Worker failed")
    print("Portable smoke test passed")


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if sys.argv[1:2] == ["--picker"]:
        import livery_picker

        sys.argv.pop(1)
        livery_picker.main()
    elif sys.argv[1:2] == ["--overlay"]:
        import wheel_navigator_overlay

        try:
            wheel_navigator_overlay.main(Path(sys.argv[2]))
        except OSError:
            pass  # Another listener may have acquired the lock.
    elif sys.argv[1:] == ["--smoke-test"]:
        smoke_test()
    else:
        import livery_app

        raise SystemExit(livery_app.main())
