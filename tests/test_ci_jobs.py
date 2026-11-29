"""tools/ci_jobs.py chooses CI's jobs by what a commit differs in from main. These keep its map
honest (every path of the repository is placed, so that a new folder cannot slip through as
"runs nothing") and keep ci.yml following what it chooses: no job that a chosen job needs is
left out, and everything runs wherever the difference is not known."""

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def load():
    spec = importlib.util.spec_from_file_location("ci_jobs", ROOT / "tools" / "ci_jobs.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["ci_jobs"] = module
    spec.loader.exec_module(module)
    return module


ci_jobs = load()
EVERYTHING = {"lint", "test", "site", "build"}
BRANCH = {
    "GITHUB_EVENT_NAME": "push",
    "GITHUB_REF": "refs/heads/feature/rust",
    "GITHUB_SHA": "c" * 40,
    "GITHUB_WORKFLOW_REF": "syntensa/libre-panel/.github/workflows/ci.yml@refs/heads/feature/rust",
}


def job(workflow, name):
    """The text of one job of a workflow."""
    start = workflow.index(f"\n  {name}:\n") + 1
    found = re.search(r"\n  [a-z][a-z0-9-]*:\n", workflow[start + 1 :])
    return workflow[start : start + 1 + found.start()] if found else workflow[start:]


def a_git(changed=(), shallow="false", parents=("base", "head"), fails=False):
    """A git that answers as a checkout with this difference would, and what it was asked."""
    asked = []

    def run(*args):
        asked.append(args)
        if fails:
            raise subprocess.CalledProcessError(128, ["git", *args])
        if args[0] == "rev-parse":
            return shallow
        if args[0] == "merge-base":
            return "b" * 40
        if args[0] == "rev-list":
            return " ".join(["m" * 40, *parents])
        if args[0] == "diff":
            return "\n".join(changed)
        raise AssertionError(args)

    return run, asked


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_every_path_of_the_repository_is_placed_by_a_rule():
    """A path no rule places runs everything; still, each folder and file at the top of the
    repository is placed on purpose (mapped to jobs, or to nothing), so a new one is too."""
    listed = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True)
    if listed.returncode != 0:
        pytest.skip("not a git checkout")
    paths = listed.stdout.splitlines()
    unplaced = sorted({path.split("/")[0] for path in paths if ci_jobs.rule_for(path) is None})
    assert unplaced == []
    for rule in ci_jobs.RULES:  # (and no rule is left over for something gone)
        assert any(path == rule or path.startswith(rule) for path in paths), rule


def test_a_change_to_the_workflows_or_to_a_path_no_rule_knows_runs_everything():
    for path in (".github/workflows/ci.yml", ".github/workflows/pages.yml", "newfolder/x.py",
                 "Makefile", "tools/ci_jobs.py", "rust/Cargo.lock", "src/x.py"):  # fmt: skip
        assert ci_jobs.jobs_for([path]) == EVERYTHING, path
    assert ci_jobs.jobs_for(["docs/RUST.md", "newfolder/x.py"]) == EVERYTHING


def test_the_website_s_live_panel_and_its_tests_run_the_website_s_jobs_without_the_build():
    for path in ("site/live/panel.js", "tests/test_site_live.py", "tests/test_pages.py"):
        assert ci_jobs.jobs_for([path]) == {"lint", "test", "site"}, path
    # the pages and their script and stylesheet: the README's pictures and the mark's tests
    # (in the Rust app's jobs) read them
    for path in ("site/site.js", "site/site.css", "site/index.html", "site/de/index.html"):
        assert ci_jobs.jobs_for([path]) == EVERYTHING, path


def test_writing_runs_the_python_tests_and_the_pictures_and_clips_run_everything():
    for path in ("docs/RUST.md", "docs/protocol/serial.md", "CHANGELOG.md", "CONTRIBUTING.md"):
        assert ci_jobs.jobs_for([path]) == {"lint", "test"}, path
    for path in ("docs/media/hero.gif", "docs/images/overview.png", "README.md", "NOTICE.md"):
        assert ci_jobs.jobs_for([path]) == EVERYTHING, path
    assert ci_jobs.jobs_for(["community/themes/glow/glow.zip"]) == set()
    assert ci_jobs.jobs_for([]) == set()


def test_a_branch_is_held_to_what_it_differs_in_from_main():
    run, asked = a_git(["docs/RUST.md"])
    chosen, said = ci_jobs.choose(BRANCH, run, lambda sha: pytest.fail("asked on a branch"))
    assert chosen == {"lint", "test"} and "1 files differ from main" in said
    assert ("merge-base", "refs/remotes/origin/main", "HEAD") in asked
    assert asked[-1] == ("diff", "--no-renames", "--name-only", "b" * 40, "HEAD")
    run, _ = a_git(["docs/RUST.md", "rust/app/src/lib.rs"])
    assert ci_jobs.choose(BRANCH, run)[0] == EVERYTHING


def test_a_pull_request_is_held_to_what_it_brings_to_its_base():
    request = {**BRANCH, "GITHUB_EVENT_NAME": "pull_request", "GITHUB_REF": "refs/pull/7/merge"}
    run, asked = a_git(["site/live/panels.json"])
    assert ci_jobs.choose(request, run)[0] == {"lint", "test", "site"}
    assert asked[-1] == ("diff", "--no-renames", "--name-only", "base", "HEAD")
    run, _ = a_git(["site/live/panels.json"], parents=("base",))  # (not the merge: unknown)
    assert ci_jobs.choose(request, run)[0] == EVERYTHING


def test_everything_runs_where_the_difference_is_not_known_or_not_asked_for():
    git, _ = a_git(["docs/RUST.md"])
    for changed in (
        {"GITHUB_EVENT_NAME": "workflow_dispatch"},
        {"GITHUB_REF": "refs/tags/v1.0.0"},
        # (release.yml calls this workflow: GitHub's variables are then the caller's)
        {"GITHUB_WORKFLOW_REF": "syntensa/libre-panel/.github/workflows/release.yml@refs/tags/v1"},
        {"GITHUB_WORKFLOW_REF": ""},
    ):
        assert ci_jobs.choose({**BRANCH, **changed}, git)[0] == EVERYTHING, changed
    shallow, _ = a_git(["docs/RUST.md"], shallow="true")
    assert ci_jobs.choose(BRANCH, shallow)[0] == EVERYTHING


def test_main_runs_everything_unless_the_same_commit_passed_on_another_branch():
    main = {**BRANCH, "GITHUB_REF": "refs/heads/main"}
    git, _ = a_git(["docs/RUST.md"])
    assert ci_jobs.choose(main, git, lambda sha: "")[0] == EVERYTHING
    chosen, said = ci_jobs.choose(main, git, lambda sha: f"https://example.invalid/runs/{sha}")
    assert chosen == set() and "passed already" in said


def test_an_error_while_choosing_runs_everything(tmp_path, monkeypatch):
    out = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def fails(env):
        raise subprocess.CalledProcessError(128, ["git", "merge-base"])

    monkeypatch.setattr(ci_jobs, "choose", fails)
    assert ci_jobs.main(["ci_jobs.py"]) == 0
    assert out.read_text("utf-8").split() == [f"{g}=true" for g in ci_jobs.GROUPS]


def test_ci_yml_follows_the_choice_and_no_job_is_left_out_silently():
    """Each job runs on its switch from the job `changes`, compared as "!= 'false'" so that a
    switch that is not there runs the job; a job that needs a skipped one is skipped by
    GitHub, so whatever `try` and `appimage` need follows the switch "build" too."""
    ci = WORKFLOW.read_text(encoding="utf-8")
    changes = job(ci, "changes")
    assert "fetch-depth: 0" in changes and "run: python tools/ci_jobs.py" in changes
    for group in ci_jobs.GROUPS:
        assert f"{group}: ${{{{ steps.jobs.outputs.{group} }}}}" in changes, group
    names = re.findall(r"^  ([a-z][a-z0-9-]*):\n", ci[ci.index("\njobs:") :], re.M)
    switch = {
        "lint": "lint",
        "test": "test",
        "site": "site",
        "engine": "build",
        "rust": "build",
        "rust-compare": "build",
        "sensor-host": "build",
        "plugin-host": "build",
    }
    assert set(names) == {"changes", "try", "appimage", "golden", *switch}
    for name, group in switch.items():
        steps = job(ci, name)
        condition = re.search(r"^    if: (.+)$", steps, re.M)
        assert condition, name
        assert f"needs.changes.outputs.{group} != 'false'" in condition[1], name
        assert re.search(r"^    needs: (\[changes.*\]|changes)$", steps, re.M), name
    assert "needs: [engine, rust, sensor-host, plugin-host]" in job(ci, "try")
    assert "needs: [plugin-host]" in job(ci, "appimage")
    for name in ("try", "appimage"):  # (their needs decide: no `if:` of their own)
        assert not re.search(r"^    if:", job(ci, name), re.M), name
    golden = job(ci, "golden")  # (the parts' answers joined, wherever the parts ran)
    assert "needs: rust-compare\n" in golden
    assert "if: ${{ !cancelled() && needs.rust-compare.result != 'skipped' }}" in golden
    assert "name: golden-Linux\n" in golden and "name: golden-Windows\n" in golden
    # (a system whose build failed does not hide the other system's comparisons)
    assert "!cancelled()" in job(ci, "rust-compare").split("\n    timeout-minutes:", 1)[0]
    assert "needs.rust.result != 'skipped'" in job(ci, "rust-compare")
    # what a run by hand asks for still holds: "quick" leaves out the test suites
    for name in ("test", "site", "rust-compare"):
        assert "!inputs.quick" in job(ci, name), name


def test_the_crates_comparisons_are_split_into_parts_each_test_in_one():
    """The comparisons once one step, now three parts side by side: none left out, none twice.
    The drawing's file is two thirds of their time: its halves are one "-k" and its "not"."""
    ci = WORKFLOW.read_text(encoding="utf-8")
    compare = job(ci, "rust-compare")
    parts = re.findall(
        r"- name: The crates against what the Python app answered \((\d) of 3\)\n"
        r"        if: matrix\.part == 'crates-(\d)'\n(?:.*\n)*?        run: (.+)",
        compare,
    )
    assert [(n, m) for n, m, _ in parts] == [("1", "1"), ("2", "2"), ("3", "3")]
    first, second, third = (run for _, _, run in parts)
    chosen = re.search(r'tests/test_rust_render\.py -k "(.+)"$', first)[1]
    assert second.endswith(f'tests/test_rust_render.py -k "not ({chosen})"')
    files = re.findall(r"tests/(\w+\.py)", third)
    assert len(files) == len(set(files)) and "test_rust_render.py" not in files
    elsewhere = {"test_rust_render.py", "test_rust_app.py", "test_rust_plugins.py",
                 "test_rust_server.py", "test_rust_wayland.py"}  # fmt: skip
    comparisons = {path.name for path in (ROOT / "tests").glob("test_rust_*.py")} - elsewhere
    assert set(files) == comparisons | {"test_branding.py", "test_design_tool.py",
                                        "test_compare_reference.py"}  # fmt: skip
    # each part's answers apart, for the job golden to join
    assert "name: golden-part-${{ runner.os }}-${{ matrix.part }}" in compare
