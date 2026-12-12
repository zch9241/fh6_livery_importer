"""Build and verify the Windows portable ZIP using the locked build group."""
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

ROOT = Path(__file__).resolve().parents[1]
NAME = "FH6-Livery-Importer"


def build():
    if sysconfig.get_platform() != "win-amd64" or sys.version_info[:2] != (3, 13):
        raise SystemExit("Use Windows x64 Python 3.13 with tkinter.")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    tag = f"v{version}"
    if os.getenv("GITHUB_REF_TYPE") == "tag" and os.environ["GITHUB_REF_NAME"] != tag:
        raise SystemExit(f"Expected tag {tag} from pyproject.toml")

    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dist) as temp:
        work = Path(temp)
        bundle = work / NAME
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--onedir", "--noupx", "--name", NAME,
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
