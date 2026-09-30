"""Install chumpy 0.70 without running its upstream setup.py.

That setup.py imports pip to read install requirements. Pip's isolated build
environment does not contain pip, so `pip install chumpy==0.70` fails with
ModuleNotFoundError: No module named 'pip'.
"""

import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

SETUP = """\
from setuptools import setup

setup(
    name="chumpy",
    version="0.70",
    packages=["chumpy"],
    install_requires=["numpy>=1.8.1", "scipy>=0.13.0", "six>=1.11.0"],
)
"""


def ensure_pip() -> None:
    """Install pip into this interpreter before any download or build."""
    subprocess.check_call([sys.executable, "-m", "ensurepip"])
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", "--upgrade", "pip", "setuptools", "wheel"]
    )


def main() -> None:
    ensure_pip()
    with tempfile.TemporaryDirectory() as temporary:
        download_dir = Path(temporary)
        subprocess.check_call(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "chumpy==0.70",
                "--no-binary=:all:",
                "--no-deps",
                "-d",
                str(download_dir),
            ]
        )
        archive = next(download_dir.glob("chumpy-*.tar.gz"))
        with tarfile.open(archive) as package:
            extract = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
            package.extractall(download_dir, **extract)
        source = next(path for path in download_dir.iterdir() if path.is_dir() and path.name.startswith("chumpy-"))
        (source / "setup.py").write_text(SETUP, encoding="utf-8")
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "--no-build-isolation", str(source)]
        )


if __name__ == "__main__":
    main()
