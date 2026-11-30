"""With the highest rights Libre Panel loads and starts nothing that programs without them may
change (rights.py): which places are safe, which programs are found there, and who has those
rights."""

import os
import re
import sys
from pathlib import Path

import pytest

from libre_panel import rights


@pytest.fixture
def elevated(monkeypatch):
    """Libre Panel runs with the highest rights; a place is safe in a folder named "safe"."""
    monkeypatch.setattr(rights, "elevated", lambda: True)
    monkeypatch.setattr(rights, "safe_place", lambda path: "safe" in Path(path).parts)


def program(folder, name):
    """An executable file ``name`` in ``folder``, as PATH finds it."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (f"{name}.exe" if sys.platform == "win32" else name)
    path.write_text("")
    path.chmod(0o755)
    return path


def found(path):
    """A path found, as the file system compares it (Windows' PATH finds "ffmpeg.EXE")."""
    return os.path.normcase(path) if path else path


def test_without_the_highest_rights_every_place_will_do(tmp_path, monkeypatch):
    monkeypatch.setattr(rights, "elevated", lambda: False)
    assert rights.safe_place(tmp_path / "anything")
    tool = program(tmp_path / "bin", "lp-tool")
    monkeypatch.setenv("PATH", str(tool.parent))
    assert found(rights.which("lp-tool")) == found(str(tool))


def test_on_windows_only_the_folders_of_administrators_are_safe(tmp_path):
    protected = [tmp_path / "Program Files", tmp_path / "Windows"]
    for folder in protected:
        folder.mkdir()
    assert rights._safe(tmp_path / "Program Files" / "ffmpeg" / "ffmpeg.exe", True, protected)
    assert rights._safe(tmp_path / "Windows" / "System32" / "x.exe", True, protected)
    assert not rights._safe(tmp_path / "Users" / "me" / "ffmpeg.exe", True, protected)
    # a way out of a protected folder is followed to where it leads
    assert not rights._safe(tmp_path / "Program Files" / ".." / "Users" / "x.exe", True, protected)
    assert not rights._safe(tmp_path / "Program Files Evil" / "x.exe", True, protected)


@pytest.mark.skipif(sys.platform == "win32", reason="owners and modes are POSIX'")
def test_as_root_a_place_is_safe_where_nobody_else_may_write_above_it(tmp_path):
    owners = (0, os.getuid())  # (the tests' own user stands in for root)
    folder = tmp_path / "bin"
    folder.mkdir(mode=0o755)
    tool = program(folder, "ffmpeg")
    assert rights._safe(tool, False, owners=owners)
    tool.chmod(0o777)  # anyone may change the program
    assert not rights._safe(tool, False, owners=owners)
    tool.chmod(0o755)
    folder.chmod(0o777)  # anyone may replace it
    assert not rights._safe(tool, False, owners=owners)
    folder.chmod(0o1777)  # unless the sticky bit keeps what is not theirs (as /tmp)
    assert rights._safe(tool, False, owners=owners)
    folder.chmod(0o755)
    assert not rights._safe(tool, False, owners=(os.getuid() + 1,))  # someone else's


def test_with_the_highest_rights_only_a_program_from_a_safe_place_is_found(
    tmp_path, monkeypatch, elevated
):
    unsafe = program(tmp_path / "user" / "bin", "lp-tool")
    monkeypatch.setenv("PATH", str(unsafe.parent))
    assert rights.which("lp-tool") is None
    safe = program(tmp_path / "safe" / "bin", "lp-tool")
    monkeypatch.setenv("PATH", os.pathsep.join([str(unsafe.parent), str(safe.parent)]))
    assert found(rights.which("lp-tool")) == found(str(safe))  # the first one that may be started


# -- who has the highest rights -------------------------------------------------------------------


real_elevated = rights.elevated  # (conftest.py replaces it for the tests; this is the real one)


def test_root_and_an_administrator_are_elevated(monkeypatch):
    monkeypatch.delenv("LP_TEST_RIGHTS", raising=False)
    monkeypatch.setattr(rights.sys, "platform", "linux")
    monkeypatch.setattr(rights.os, "geteuid", lambda: 0, raising=False)
    assert real_elevated() is True
    monkeypatch.setattr(rights.os, "geteuid", lambda: 1000, raising=False)
    assert real_elevated() is False
    monkeypatch.delattr(rights.os, "geteuid", raising=False)  # no such thing there
    assert real_elevated() is False

    monkeypatch.setattr(rights.sys, "platform", "win32")
    for answer in (True, False):
        monkeypatch.setattr(rights, "is_admin", lambda answer=answer: answer)
        assert real_elevated() is answer


def test_the_tests_rights_only_ever_hold_back_more(monkeypatch):
    """LP_TEST_RIGHTS, which the Rust app's tests give it and its plugin host inherits:
    "admin" is with the highest rights, whoever runs the tests. "user" does not take them
    away here: a variable of the user's environment must not turn off what is held back."""
    monkeypatch.setattr(rights.sys, "platform", "linux")
    for euid in (0, 1000):
        monkeypatch.setattr(rights.os, "geteuid", lambda euid=euid: euid, raising=False)
        monkeypatch.setenv("LP_TEST_RIGHTS", "admin")
        assert real_elevated() is True
        for told in ("user", "", "Admin"):
            monkeypatch.setenv("LP_TEST_RIGHTS", told)
            assert real_elevated() is (euid == 0), (told, euid)
    monkeypatch.setattr(rights.sys, "platform", "win32")
    monkeypatch.setattr(rights, "is_admin", lambda: True)
    monkeypatch.setenv("LP_TEST_RIGHTS", "user")
    assert real_elevated() is True


# -- the path judged is the path used -------------------------------------------------------------


def test_with_the_highest_rights_plugin_folders_are_read_where_the_folder_judged_lies(
    tmp_path, monkeypatch
):
    """The plugins folder is resolved before it is judged, and what is read and put on sys.path
    is that folder: a link switched after the check leads nowhere new. Without the rights the
    folder is read as it is written."""
    from libre_panel.plugins import loader

    real = tmp_path / "safe" / "plugins"
    plugin = real / "mine"
    plugin.mkdir(parents=True)
    (plugin / loader.PLUGIN_FILENAME).write_text(
        f'api = {loader.API_VERSION}\n[entry-points."libre_panel.sensors"]\nmine = "mine:Mine"\n',
        encoding="utf-8",
    )
    link = tmp_path / "plugins"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("no symbolic links here")

    def folders(registry):
        return [found.folder for kind in registry.parts.values() for found in kind.values()
                if found.folder is not None]  # fmt: skip

    monkeypatch.setattr(rights, "safe_place", lambda path: "safe" in Path(path).resolve().parts)
    monkeypatch.setattr(rights, "elevated", lambda: True)
    assert folders(loader.discover(link)) == [plugin.resolve()]
    monkeypatch.setattr(rights, "elevated", lambda: False)
    assert folders(loader.discover(link)) == [link / "mine"]


# -- what only the tests and developers set -------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent

# The variables that name a program or its arguments, a library, a file or folder read as if it
# were the real thing or written to, or a place something is fetched from: read only through
# lp_rights' believed_var (rust/rights), which gives nothing where a program without the rights
# may have set them. ($S/work/sec2/variables.tsv sorts every variable the app reads.)
GATED = frozenset("""
    LIBRE_PANEL_PLUGIN_HOST LIBRE_PANEL_PLUGIN_HOST_ARGS CODEX_HOME LP_TEST_RIGHTS
    LP_LIBFREETYPE LP_LIBHARFBUZZ LP_LIBFRIBIDI LP_LIBWEBP LP_LIBWEBPDEMUX LP_LIBWEBPMUX LP_LIBJPEG
    LP_RELEASES_FILE LP_RELEASE_FILES_DIR LP_RUNNING_VERSION LP_INSTALL_KIND LP_INSTALL_SPAWN
    LP_TEST_AUTOSTART LP_TEST_BUS LP_ENGINE_LINK LP_ENGINE_PRESENT LP_ENGINE_OTHERS LP_ENGINE_ARGS
    LP_ENGINE_STAY_MS LP_ENGINE_MODEL LP_HOST_SCRIPT LP_DEMO_READINGS LP_HARDWARE LP_LINUX_ROOT
    LP_SETUP_ROOT LP_WEATHER_URL LP_OPENWEATHERMAP_URL LP_GEOCODING_URL LP_COMMUNITY_INDEX
""".split())  # fmt: skip


def _arguments(text: str, start: int) -> str:
    """The arguments of a call whose parenthesis opens before ``start``."""
    depth = 1
    for at in range(start, len(text)):
        depth += {"(": 1, ")": -1}.get(text[at], 0)
        if depth == 0:
            return text[start:at]
    return text[start:]


def read_directly(files: dict[str, str]) -> dict[str, set[str]]:
    """The variables each Rust file reads from the environment itself (std::env::var or
    var_os): named in the call, by a constant, or given to a closure or a function of the file
    that reads the one it is given."""
    constants = {name: value for text in files.values()
                 for name, value in re.findall(r'const (\w+): &str = "(\w+)";', text)}  # fmt: skip
    read: dict[str, set[str]] = {}
    for file, text in files.items():
        for call in re.finditer(r"env::var(?:_os)?\(\s*([\w:]+|\"\w+\")\s*\)", text):
            given = call.group(1)
            names: set[str] = set()
            if given.startswith('"'):
                names.add(given.strip('"'))
            elif given.split("::")[-1].isupper():
                names.add(constants.get(given.split("::")[-1], given))
            else:
                before = text[: call.start()]
                binding = rf"(?:let|fn) (\w+)\s*=?\s*[|(][^|)]*\b{given}\b"
                reader = list(re.finditer(binding, before))
                bound = list(re.finditer(rf"let {given} = ([^;]*);", before))
                if reader:
                    for use in re.finditer(rf"\b{reader[-1].group(1)}\(", text):
                        given_to = _arguments(text, use.end())
                        names |= set(re.findall(r'"([A-Z][A-Z0-9_]+)"', given_to))
                elif bound:
                    names |= set(re.findall(r'"(\w+)"', bound[-1].group(1)))
            read.setdefault(file, set()).update(names)
    return read


def test_what_only_the_tests_and_developers_set_is_read_through_the_gate():
    rust = [path for folder in ("rust", "engine") for path in (ROOT / folder).rglob("*.rs")
            if "target" not in path.parts and path.name not in ("build.rs", "winres.rs")
            and not path.is_relative_to(ROOT / "rust" / "rights")]  # fmt: skip
    files = {str(path.relative_to(ROOT)): path.read_text(encoding="utf-8") for path in rust}
    read = read_directly(files)
    # (the reading finds what is read past the gate: the user's own settings, and data)
    everything = set().union(*read.values())
    assert {"LIBRE_PANEL_HOME", "LIBRE_PANEL_ENGINE", "LP_TZDATA", "USERPROFILE"} <= everything
    past = {file: sorted(names & GATED) for file, names in read.items() if names & GATED}
    assert past == {}
    python = (ROOT / "src" / "libre_panel").rglob("*.py")
    asked = r"os\.environ(?:\.get)?[(\[]\s*\"(\w+)\""
    said = {name for path in python for name in re.findall(asked, path.read_text(encoding="utf-8"))}
    assert "LIBRE_PANEL_HOME" in said and not (said - {"LP_TEST_RIGHTS"}) & GATED
