"""Install and run Fiji with SNT for the lab's tools, on macOS, Windows and Linux.

Run through Pixi from the repository root (see pixi.toml):

    pixi run fiji-setup                     find Fiji, or download it into ~/Fiji, add SNT, copy the lab scripts
    pixi run fiji-setup --fiji <folder>     use the Fiji you already have
    pixi run fiji                           open Fiji
    pixi run fiji-script <script> "<key='value',...>"    run a Fiji script headless (output in the terminal)

Fiji is not a conda package, so pixi.lock can't pin it. This script installs the official Fiji
download and subscribes it to the Neuroanatomy update site, which carries SNT (Plugins > Neuroanatomy >
SNT). Run fiji-setup again to update both. It uses only the Python standard library.

The lab's Fiji scripts are copied into Fiji's menus:
    analysis/rbpms-count/scripts/review_fiji.groovy  ->  Plugins > RGC > Review Fields
    analysis/sholl/fiji/*.groovy, *.ijm               ->  Plugins > Sholl > ...
"""
from __future__ import annotations

import argparse
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(os.environ.get("PIXI_PROJECT_ROOT") or Path(__file__).resolve().parents[2])
SAVED = ROOT / ".pixi" / "fiji-path.txt"          # .pixi/ is never committed
UPDATE_SITES = {"Neuroanatomy": "https://sites.imagej.net/Neuroanatomy/"}   # SNT
# Official Fiji downloads (bundled Java). Override with --url or FIJI_URL, or give a zip you already have with --zip.
FIJI_URL = "https://downloads.imagej.net/fiji/stable/fiji-stable-{platform}-jdk.zip"
LAB_SCRIPTS = [
    ("analysis/rbpms-count/scripts/review_fiji.groovy", "RGC/Review_Fields.groovy"),
]
LAB_SCRIPT_DIRS = [("analysis/sholl/fiji", "Sholl")]


def fiji_platform() -> str:
    arm = platform.machine().lower() in ("arm64", "aarch64")
    if sys.platform == "darwin":
        return "macos-arm64" if arm else "macos64"
    if sys.platform == "win32":
        return "win-arm64" if arm else "win64"
    return "linux-arm64" if arm else "linux64"


def launcher(fiji: Path) -> Path | None:
    """The Fiji executable inside a Fiji folder (new Jaunch launcher first, then the old ImageJ one)."""
    names = {
        "darwin": ["Fiji.app/Contents/MacOS/fiji-macos-arm64", "Fiji.app/Contents/MacOS/fiji-macos-x64",
                   "Contents/MacOS/fiji-macos-arm64", "Contents/MacOS/fiji-macos-x64",
                   "Contents/MacOS/ImageJ-macosx"],
        "win32": ["fiji-windows-x64.exe", "fiji-windows-arm64.exe", "ImageJ-win64.exe"],
    }.get(sys.platform, ["fiji-linux-x64", "fiji-linux-arm64", "ImageJ-linux64"])
    for name in names:
        if (fiji / name).is_file():
            return fiji / name
    return None


def is_fiji(path: Path) -> bool:
    return path.is_dir() and (path / "jars").is_dir() and launcher(path) is not None


def candidates() -> list[Path]:
    home = Path.home()
    places = [home, home / "Documents", home / "Desktop", home / "Applications", Path("/Applications")]
    if sys.platform == "win32":
        places += [Path(os.environ.get("LOCALAPPDATA", home)), Path("C:/")]
    return [p / n for p in places for n in ("Fiji", "Fiji.app")]


def find_fiji(given: str | None) -> Path | None:
    for p in [given, os.environ.get("FIJI_DIR")]:
        if p:
            path = Path(p).expanduser().resolve()
            if not is_fiji(path):
                sys.exit(f"Not a Fiji folder (no jars/ and launcher): {path}")
            return path
    if SAVED.is_file():
        path = Path(SAVED.read_text().strip())
        if is_fiji(path):
            return path
    return next((p for p in candidates() if is_fiji(p)), None)


def java(fiji: Path) -> Path:
    """Fiji's bundled Java (java/<platform>/<jdk>/[Contents/Home/]bin/java)."""
    exe = "java.exe" if sys.platform == "win32" else "java"
    found = sorted((fiji / "java").glob(f"**/bin/{exe}"))
    if not found:
        sys.exit(f"No bundled Java in {fiji / 'java'}. Download Fiji with Java included, or run fiji-setup --download.")
    plat = [j for j in found if fiji_platform() in j.parts]
    return (plat or found)[0]


def java_cmd(fiji: Path, main: str, *args: str, memory: str | None = None) -> list[str]:
    """Run a Fiji main class with its own Java, bypassing the launcher: the Windows launcher is a GUI
    program and drops terminal output and exit codes (same approach as simple-rgc/scripts/fiji_headless.sh)."""
    sep = ";" if sys.platform == "win32" else ":"
    cp = sep.join(str(fiji / p) for p in ("jars/*", "jars/bio-formats/*", "plugins/*"))
    lib = fiji / "lib" / fiji_platform()
    return [str(java(fiji)), f"-Xmx{memory or os.environ.get('FIJI_MEM', '8g')}", "-XX:+UseG1GC",
            "--add-opens=java.base/java.lang=ALL-UNNAMED", "-Djava.awt.headless=true",
            "-Dpython.cachedir.skip=true", f"-Dplugins.dir={fiji}", f"-Dimagej.dir={fiji}", f"-Dij.dir={fiji}",
            f"-Dfiji.dir={fiji}", f"-Djava.library.path={lib}", "-Dscijava.context.strict=false",
            f"-Dscijava.app.directory={fiji}", "-Dscijava.log.level=warn", "-cp", cp, main, *args]


def extract(zip_path: Path, dest: Path) -> Path:
    """Unzip keeping symlinks and executable bits (macOS app bundles need both)."""
    dest.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and shutil.which("ditto"):
        subprocess.run(["ditto", "-x", "-k", str(zip_path), str(dest)], check=True)
        with zipfile.ZipFile(zip_path) as z:
            top = {n.split("/")[0] for n in z.namelist() if n.strip("/")}
    else:
        with zipfile.ZipFile(zip_path) as z:
            top = {n.split("/")[0] for n in z.namelist() if n.strip("/")}
            for info in z.infolist():
                target = (dest / info.filename).resolve()
                if not str(target).startswith(str(dest.resolve())):
                    sys.exit(f"Unsafe path in zip: {info.filename}")
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode) and sys.platform != "win32":
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.is_symlink() or target.exists():
                        target.unlink()
                    os.symlink(z.read(info).decode(), target)
                    continue
                z.extract(info, dest)
                if mode and sys.platform != "win32" and not info.is_dir():
                    os.chmod(target, stat.S_IMODE(mode))
    names = [dest / t for t in top]
    return next((p for p in names if is_fiji(p)), names[0] if len(names) == 1 else dest)


def download(url: str | None, zip_file: str | None, parent: Path) -> Path:
    if zip_file:
        zip_path = Path(zip_file).expanduser()
    else:
        url = url or os.environ.get("FIJI_URL") or FIJI_URL.format(platform=fiji_platform())
        zip_path = Path(tempfile.gettempdir()) / Path(url).name
        print(f"Downloading Fiji (about 1 GB) from\n  {url}")
        urllib.request.urlretrieve(url, zip_path)
    print(f"Unpacking into {parent} ...")
    fiji = extract(zip_path, parent)
    if not is_fiji(fiji):
        sys.exit(f"The download did not unpack into a Fiji folder ({fiji}). Download Fiji yourself from "
                 "https://fiji.sc and run: pixi run fiji-setup --fiji <the Fiji folder>")
    return fiji


def updater(fiji: Path, *args: str) -> int:
    return subprocess.run(java_cmd(fiji, "net.imagej.updater.CommandLine", *args, memory="2g")).returncode


def install_scripts(fiji: Path) -> None:
    menu = fiji / "scripts" / "Plugins"
    pairs = [(ROOT / src, menu / dst) for src, dst in LAB_SCRIPTS]
    for src_dir, sub in LAB_SCRIPT_DIRS:
        for f in sorted((ROOT / src_dir).glob("*")):
            if f.suffix in (".groovy", ".ijm", ".py", ".bsh"):
                pairs.append((f, menu / sub / f.name))
    for src, dst in pairs:
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            print(f"  {dst.relative_to(fiji)}")


def setup(a) -> None:
    fiji = None if a.download else find_fiji(a.fiji)
    if fiji is None:
        fiji = download(a.url, a.zip, Path(a.into).expanduser())
    print(f"Fiji: {fiji}")
    for name, url in UPDATE_SITES.items():
        if updater(fiji, "add-update-site", name, url) != 0:
            print(f"  ({name} update site is probably already on; continuing)")
    print("Updating Fiji and SNT (a few minutes the first time) ...")
    if updater(fiji, "update") != 0:
        sys.exit("The Fiji updater failed. Open Fiji, run Help > Update..., tick Neuroanatomy under "
                 "Manage Update Sites, apply, then run fiji-setup again for the lab scripts.")
    print("Lab scripts:")
    install_scripts(fiji)
    SAVED.parent.mkdir(parents=True, exist_ok=True)
    SAVED.write_text(str(fiji))
    print("Done. Open Fiji with: pixi run fiji   (SNT: Plugins > Neuroanatomy > SNT)")


def need_fiji(given: str | None) -> Path:
    fiji = find_fiji(given)
    if fiji is None:
        sys.exit("Fiji not found. Run: pixi run fiji-setup   (or fiji-setup --fiji <your Fiji folder>)")
    return fiji


def run(a) -> None:
    fiji = need_fiji(a.fiji)
    sys.exit(subprocess.run([str(launcher(fiji)), *a.args]).returncode)


def script(a) -> None:
    fiji = need_fiji(a.fiji)
    path = Path(a.script).expanduser().resolve()
    if not path.is_file():
        sys.exit(f"No such script: {path}")
    cmd = java_cmd(fiji, "net.imagej.Main", "--headless", "--run", str(path), *( [a.params] if a.params else []))
    sys.exit(subprocess.run(cmd).returncode)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--fiji", help="Fiji folder to use (default: FIJI_DIR, the last one set up, or a usual place)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup", help="install or update Fiji + SNT and copy the lab scripts")
    s.add_argument("--fiji", dest="fiji_sub", help="use this Fiji folder")
    s.add_argument("--download", action="store_true", help="download a fresh Fiji even if one is found")
    s.add_argument("--url", help="Fiji zip to download (default: official stable build for this computer)")
    s.add_argument("--zip", help="a Fiji zip already downloaded")
    s.add_argument("--into", default=str(Path.home()), help="folder to unpack Fiji into (default: your home folder)")
    r = sub.add_parser("run", help="open Fiji")
    r.add_argument("args", nargs=argparse.REMAINDER, help="passed to Fiji")
    sc = sub.add_parser("script", help="run a Fiji script headless")
    sc.add_argument("script")
    sc.add_argument("params", nargs="?", help="script parameters: \"key='value',key2=3\"")
    a = p.parse_args(argv)
    a.fiji = getattr(a, "fiji_sub", None) or a.fiji
    {"setup": setup, "run": run, "script": script}[a.cmd](a)


if __name__ == "__main__":
    main()
