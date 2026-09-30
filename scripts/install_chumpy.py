"""Install chumpy 0.70 without running its upstream setup.py.

That setup.py imports pip to read install requirements. Pip's isolated build
environment does not contain pip, so `pip install chumpy==0.70` fails with
ModuleNotFoundError: No module named 'pip'.
"""

import json
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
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


def download_sdist(destination: Path) -> Path:
    """Fetch the sdist over HTTP. pip download builds it and runs setup.py."""
    with urllib.request.urlopen("https://pypi.org/pypi/chumpy/0.70/json", timeout=60) as response:
        metadata = json.load(response)
    sdist = next(item for item in metadata["urls"] if item["packagetype"] == "sdist")
    archive = destination / sdist["filename"]
    urllib.request.urlretrieve(sdist["url"], archive)
    return archive


def main() -> None:
    ensure_pip()
    with tempfile.TemporaryDirectory() as temporary:
        download_dir = Path(temporary)
        archive = download_sdist(download_dir)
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
