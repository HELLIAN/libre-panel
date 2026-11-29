"""Make the website's live panel: Libre Panel's renderer for a browser, and what it shows.

    python tools/web_panel.py [--freetype DIR] [--out site/live] [--only program|data|catalog]

The website's panel is no clip: the page runs the crates that draw a panel's frames, built as
WebAssembly (rust/web, docs/WEBSITE.md). This makes its three files in site/live:

- panel.wasm.gz: the program. FreeType, which the app loads as a library where it runs, is
  compiled into it from its sources (the release the app's downloads carry, fetched from
  FreeType's own site and checked; ``--freetype`` names a folder that has them already).
- panel.pack.gz: the files it reads, kept in memory by the page: the app's themes and fonts,
  the German words, and the demo's readings as the app itself tells them (lp-check, built in
  rust/): a snapshot with its histories, four minutes of it second by second, and the
  pictures of what plays.
- panels.json: the catalog of the panels, for the page's panel finder (``--only catalog``
  writes it alone, after a model was added or confirmed).

It needs clang and llvm-ar with the wasm32 target, the Rust target wasm32-wasip1
(``rustup target add wasm32-wasip1``) and lp-check (``cargo build --release`` in rust/). The
files are made for a release with its pictures and clips (docs/RELEASING.md) and kept in the
repository, as those are: the website's workflow only puts the site together.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lp_check import ask  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "rust" / "web"

# FreeType as the app's downloads carry it (Pillow 13's): its sources, from its own site.
FREETYPE = "2.14.3"
FREETYPE_URL = f"https://download.savannah.gnu.org/releases/freetype/freetype-{FREETYPE}.tar.xz"
FREETYPE_SHA256 = "36bc4f1cc413335368ee656c42afca65c5a3987e8768cc28cf11ba775e785a5f"
# The parts of it the panel's fonts need (TrueType outlines, hinted, drawn smooth; a stroke
# for outlined lettering), each of them one file as FreeType's own build has them.
FREETYPE_SOURCES = (
    "base/ftsystem.c", "base/ftinit.c", "base/ftdebug.c", "base/ftbase.c", "base/ftglyph.c",
    "base/ftbitmap.c", "base/ftstroke.c", "base/ftbbox.c", "base/ftmm.c", "base/ftsynth.c",
    "truetype/truetype.c", "sfnt/sfnt.c", "psnames/psnames.c", "smooth/smooth.c",
    "raster/raster.c", "autofit/autofit.c", "gzip/ftgzip.c",
)  # fmt: skip

# The demo the panel shows: from this moment on (a Friday morning; the page's own clock is on
# the panel), a second a row. The same moment each time: the same files unless the app's demo
# changes.
WHEN = 1791533304.0
SECONDS = 240
# (a quarter of an hour of history: the longest graph of the app's themes shows two minutes)
HISTORY = 900
# The fonts the app's themes are set in; the others it carries (a mono, and Liberation Sans
# for letters Barlow has none of) no theme asks for in the languages of the website.
FONTS = ("Barlow-Regular", "Barlow-Medium", "Barlow-SemiBold", "Barlow-Bold",
         "BarlowCondensed-Medium", "BarlowCondensed-SemiBold")  # fmt: skip
LANGUAGES = ("en", "de")
PACK_MAGIC = b"LPK1"


def said(command: list[str], **kwargs: Any) -> None:
    done = subprocess.run(command, capture_output=True, encoding="utf-8", **kwargs)
    if done.returncode:
        raise SystemExit(f"{' '.join(command[:3])} ...: {done.stderr.strip()[-2000:]}")


# -- the program -------------------------------------------------------------------------------


def freetype_sources(work: Path, given: Path | None) -> Path:
    """FreeType's sources: the folder given, else its release fetched and checked."""
    if given is not None:
        if not (given / "src" / "base" / "ftbase.c").is_file():
            raise SystemExit(f"{given} does not hold FreeType's sources")
        return given
    archive = work / f"freetype-{FREETYPE}.tar.xz"
    with urllib.request.urlopen(FREETYPE_URL, timeout=120) as answer:
        data = answer.read()
    if hashlib.sha256(data).hexdigest() != FREETYPE_SHA256:
        raise SystemExit(f"{FREETYPE_URL} is not the file this was written for (its SHA-256)")
    archive.write_bytes(data)
    with tarfile.open(archive) as files:
        files.extractall(work, filter="data")
    return work / f"freetype-{FREETYPE}"


def build_freetype(sources: Path, out: Path) -> None:
    """libfreetype.a in ``out``, for WebAssembly: each part compiled against the few C headers
    of rust/web/freetype (the WASI target's C library comes with Rust, without headers)."""
    resource = subprocess.run(["clang", "-print-resource-dir"], capture_output=True,
                              encoding="utf-8", check=True).stdout.strip()  # fmt: skip
    ours = WEB / "freetype"
    objects = []
    for source in FREETYPE_SOURCES:
        made = out / (Path(source).stem + ".o")
        said(["clang", "--target=wasm32-wasi", "-O2", "-ffreestanding", "-nostdinc",
              "-isystem", f"{resource}/include", "-isystem", str(ours / "libc"),
              f"-I{ours / 'config'}", f"-I{sources / 'include'}", "-DFT2_BUILD_LIBRARY",
              "-DFT_CONFIG_MODULES_H=<ftmodule.h>", "-c", str(sources / "src" / source),
              "-o", str(made)])  # fmt: skip
        objects.append(str(made))
    archive = out / "libfreetype.a"
    archive.unlink(missing_ok=True)
    said(["llvm-ar", "rcs", str(archive), *objects])


def build_program(work: Path, freetype: Path | None) -> bytes:
    """The renderer as WebAssembly: rust/web built with FreeType in it."""
    library = work / "freetype-lib"
    library.mkdir()
    build_freetype(freetype_sources(work, freetype), library)
    target = Path(os.environ.get("CARGO_TARGET_DIR") or WEB / "target")
    env = {**os.environ, "LP_WEB_FREETYPE": str(library), "CARGO_TARGET_DIR": str(target)}
    said(["cargo", "build", "--release", "--locked"], cwd=WEB, env=env)
    return (target / "wasm32-wasip1" / "release" / "lp_web.wasm").read_bytes()


# -- what it shows ---------------------------------------------------------------------------


def plain(value: Any) -> Any:
    """A reading's value as lp-check wrote it, as JSON has it: a float a number with its
    point, an int an int, a text a text."""
    if isinstance(value, dict):
        return float(value["float"]) if "float" in value else str(value.get("repr", ""))
    return value


def short(number: Any) -> Any:
    """A number of the tape or a history with the five digits a panel can show of it."""
    return float(f"{number:.5g}") if isinstance(number, float) else number


def demo(pictures: Path) -> dict[str, bytes]:
    """The demo's files: its readings in each language, the histories, the tape and the
    pictures (written to ``pictures`` by lp-check)."""
    asked = {"op": "demo", "locale": str(ROOT / "data" / "locale"), "samples": HISTORY}
    first = {**asked, "times": [WHEN], "fonts": str(ROOT / "data" / "fonts"),
             "pictures_to": str(pictures)}  # fmt: skip
    cases = [{**first, "language": LANGUAGES[0]}]
    cases += [{**asked, "times": [WHEN], "language": code} for code in LANGUAGES[1:]]
    cases.append({**asked, "times": [WHEN + n for n in range(SECONDS)], "samples": 1,
                  "language": LANGUAGES[0]})  # fmt: skip
    *told, tape = ask(cases)
    files: dict[str, bytes] = {}

    def written(data: Any) -> bytes:
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    for code, answer in zip(LANGUAGES, told, strict=True):
        readings = answer["snapshots"][0]["readings"]
        rows = [[key, plain(value), unit, label, origin]
                for key, value, unit, label, origin in readings]  # fmt: skip
        files[f"demo/readings-{code}.json"] = written(rows)
    history = {key: [short(float(value)) for value in values]
               for key, values in told[0]["snapshots"][0]["history"]}  # fmt: skip
    files["demo/history.json"] = written(history)
    # the tape: the numbers that change over its seconds, a row a second
    seconds = [{key: plain(value) for key, value, *_ in snapshot["readings"]}
               for snapshot in tape["snapshots"]]  # fmt: skip
    keys = [key for key, value in seconds[0].items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            and any(second.get(key) != value for second in seconds)]  # fmt: skip
    rows = [[short(second[key]) for key in keys] for second in seconds]
    files["demo/tape.json"] = written({"keys": keys, "rows": rows})
    for picture in sorted(pictures.glob("*.png")):
        files[f"demo/pictures/{picture.name}"] = picture.read_bytes()
    return files


def data_files(work: Path) -> dict[str, bytes]:
    """Every file the program reads, by its path in the page's memory."""
    files: dict[str, bytes] = {}
    for font in FONTS:
        files[f"fonts/{font}.ttf"] = (ROOT / "data" / "fonts" / f"{font}.ttf").read_bytes()
    themes = ROOT / "data" / "themes"
    for file in sorted(themes.rglob("*")):
        if file.is_file():
            files[f"themes/{file.relative_to(themes).as_posix()}"] = file.read_bytes()
    for code in LANGUAGES[1:]:
        files[f"locale/{code}.json"] = (ROOT / "data" / "locale" / f"{code}.json").read_bytes()
    pictures = work / "pictures"
    pictures.mkdir()
    files.update(demo(pictures))
    return files


def pack(files: dict[str, bytes]) -> bytes:
    """The files as one: "LPK1", how many, each one's path and length, then what is in them
    in that order (site/live/panel.js takes it apart)."""
    head = [PACK_MAGIC, struct.pack("<I", len(files))]
    for path, data in files.items():
        name = path.encode("utf-8")
        head += [struct.pack("<H", len(name)), name, struct.pack("<I", len(data))]
    return b"".join([*head, *files.values()])


def catalog() -> list[dict[str, Any]]:
    """The panels of the catalog as the page's finder shows them: what each is, its frames,
    how it is connected, its USB ids and how far its driver is."""
    (answer,) = ask([{"op": "theme_tables"}])
    panels = []
    for model in json.loads(answer["tables"])["MODELS"]:
        width, height = model["landscape"]
        panels.append({
            "id": model["id"], "vendor": model["vendor"], "label": model["label"],
            "inch": model["size_inch"], "round": model["shape"] == "round",
            "width": width, "height": height, "driver": model["driver"],
            "protocol": model["protocol_name"], "usb": model["usb_ids"],
        })  # fmt: skip
    return panels


def squeezed(data: bytes) -> bytes:
    """gzip, the same bytes for the same data (no time, no name)."""
    return gzip.compress(data, compresslevel=9, mtime=0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--freetype", type=Path, help="FreeType's sources, unpacked")
    parser.add_argument("--out", type=Path, default=ROOT / "site" / "live")
    parser.add_argument(
        "--only", choices=("program", "data", "catalog"), help="make only this part"
    )
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        if args.only in (None, "program"):
            program = build_program(work, args.freetype)
            (args.out / "panel.wasm.gz").write_bytes(squeezed(program))
            print(f"panel.wasm.gz: {len(program)} bytes of program")
        if args.only in (None, "data"):
            files = data_files(work)
            (args.out / "panel.pack.gz").write_bytes(squeezed(pack(files)))
            print(f"panel.pack.gz: {len(files)} files, {sum(map(len, files.values()))} bytes")
        if args.only in (None, "data", "catalog"):
            panels = catalog()
            text = json.dumps(panels, ensure_ascii=False, separators=(",", ":"))
            (args.out / "panels.json").write_text(text + "\n", encoding="utf-8")
            print(f"panels.json: {len(panels)} panels")
    for name in ("panel.wasm.gz", "panel.pack.gz", "panels.json"):
        if (args.out / name).is_file():
            print(f"{name}: {(args.out / name).stat().st_size} bytes to load")
    shutil.rmtree(WEB / "target" / "wasm32-wasip1" / "release" / "incremental", ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
