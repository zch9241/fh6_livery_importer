"""Build and verify the Windows portable ZIP using the locked build group."""
import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
from importlib.metadata import distribution
from pathlib import Path

import build_trial_presentmon as collector

ROOT = Path(__file__).resolve().parents[1]
NAME = "FH6-Livery-Importer"


def build():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--presentmon", type=Path, default=ROOT / "build/PresentMon")
    parser.add_argument("--cereal", type=Path, default=ROOT / "build/cereal")
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    if sysconfig.get_platform() != "win-amd64" or sys.version_info[:2] != (3, 13):
        raise SystemExit("Use Windows x64 Python 3.13 with tkinter.")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    tag = f"v{version}"
    if os.getenv("GITHUB_REF_TYPE") == "tag" and os.environ["GITHUB_REF_NAME"] != tag:
        raise SystemExit(f"Expected tag {tag} from pyproject.toml")

    # The compiler and SDK affect the binary. Pin the source revisions in the
    # builder and freeze this build's digest inside the importer executable.
    subprocess.run([sys.executable, collector.__file__, args.presentmon, args.cereal], check=True)
    binary = collector.OUT / collector.NAME
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    dist = args.dist.resolve()
    dist.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dist) as temp:
        work = Path(temp)
        bundle = work / NAME
        hook = work / "collector_hash.py"
        hook.write_text(f"import sys\nsys._fh6_presentmon_sha256 = {digest!r}\n", "ascii")
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--onedir", "--noupx", "--name", NAME,
            "--add-data", f"{ROOT / 'livery_preview' / 'wheel_sizes.json'}:livery_preview",
            "--runtime-hook", str(hook),
            "--specpath", str(work), "--distpath", str(work), "--workpath", str(work / "build"),
            "--log-level", "WARN", "portable.py",
        ], cwd=ROOT, check=True, env={**os.environ, "PYINSTALLER_CONFIG_DIR": str(work / "cache")})

        # Only ship tracked assets, never local backups, staging or settings.
        files = subprocess.check_output(
            ["git", "ls-files", "-z", "--", "home_ui", "review_ui", "material_ui"], cwd=ROOT,
        ).decode("utf-8").split("\0")
        for asset in filter(None, files):
            target = bundle / "_internal" / asset
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / asset, target)
        for doc in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            shutil.copyfile(ROOT / doc, bundle / doc)
        (bundle / "tools").mkdir()
        shutil.copyfile(binary, bundle / "tools" / binary.name)
        for license_name in ("LICENSE.PresentMon.txt", "LICENSE.cereal.txt"):
            shutil.copyfile(collector.OUT / license_name, bundle / license_name)
        shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", bundle / "LICENSE.python.txt")
        pillow = distribution("pillow")
        license_file = next(p for p in pillow.files if str(p).endswith(".dist-info/licenses/LICENSE"))
        shutil.copyfile(license_file.locate(), bundle / "LICENSE.pillow.txt")

        subprocess.run([bundle / f"{NAME}.exe", "--smoke-test"], cwd=work, check=True, timeout=60)
        archive = Path(shutil.make_archive(str(dist / f"{NAME}-{tag}-win64"), "zip", work, NAME))
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        (dist / "SHA256SUMS.txt").write_text(f"{digest}  {archive.name}\n", encoding="ascii", newline="\n")
        print(archive)


if __name__ == "__main__":
    build()
