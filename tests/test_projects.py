"""Each test makes a small project and runs pytest on it, in a process of its own."""

import os
import re
import sys
import xml.etree.ElementTree as ET

import pytest
from ruff.__main__ import find_ruff_bin

pytest_plugins = ["pytester"]

UNUSED_IMPORT = "import os\n"
UNFORMATTED = "x  =  1\n"


@pytest.fixture
def run(pytester):
    def run(*args):
        return pytester.runpytest_subprocess("-W", "error", *args)

    return run


@pytest.fixture
def write(pytester):
    def write(path, text=""):
        file = pytester.path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8", newline="\n")

    return write


@pytest.fixture
def runs(pytester):
    """Return a function that says which runs of ruff pytest did."""
    pytester.makeconftest(
        """
        import pytest_ruff

        collect_ignore = ["conftest.py"]
        Popen = pytest_ruff.Popen


        def log_and_run(command, **kwargs):
            with open("runs", "a") as log:
                log.write(command[1] + "\\n")
            return Popen(command, **kwargs)


        pytest_ruff.Popen = log_and_run
        """
    )
    return lambda: sorted((pytester.path / "runs").read_text().split())


def test_one_run_for_all_the_files(run, write, runs):
    for name in ("a.py", "b.py", "folder/c.py"):
        write(name)

    result = run("--ruff", "--ruff-format")

    result.assert_outcomes(passed=6)
    assert runs() == ["check", "format"]


@pytest.mark.parametrize("color", ["", "1"])
def test_one_more_run_for_each_failure(run, write, runs, monkeypatch, color):
    monkeypatch.setenv("FORCE_COLOR", color)
    for name in ("a.py", "b.py", "folder/c.py"):
        write(name)
    # A line of the diff is "--- text", like the first line of the diff of a file.
    write("folder/bad.py", 'import os\n\n\ndef f():\n    """\n-- text\n    """\n')

    result = run("--ruff", "--ruff-format")

    result.assert_outcomes(passed=6, failed=2)
    assert runs() == ["check", "check", "format", "format"]


def test_no_run_for_the_items_of_other_plugins(run, write, runs):
    # ruff would read this file as Python.
    write("doc.txt", ">>> 1\n1\n")
    write("ok.py")

    result = run("--ruff-format", "--doctest-glob=*.txt")

    result.assert_outcomes(passed=2)
    assert runs() == ["format"]


def test_one_run_for_each_worker(run, write, runs):
    for number in range(8):
        write(f"ok_{number}.py")
    write("bad.py", UNUSED_IMPORT)

    result = run("--ruff", "-n", "2")

    result.assert_outcomes(passed=8, failed=1)
    assert len(runs()) <= 3


@pytest.mark.parametrize("option", ["--ruff", "--ruff-format"])
def test_broken_configuration_of_one_folder(run, write, pytester, option):
    # It stops ruff before the first file.
    write("ok.py")
    write("bad.py", UNUSED_IMPORT + UNFORMATTED)
    write("broken/ruff.toml", "broken = 1\n")
    write("broken/ok.py")

    result = run(option, "--junitxml=report.xml")

    result.assert_outcomes(passed=1, failed=2)
    report = ET.parse(pytester.path / "report.xml")
    bad, broken = (failure.get("message") for failure in report.iter("failure"))
    assert "`os` imported but unused" in bad or bad == "File would be reformatted"
    assert "unknown field `broken`" in broken
    assert bad == bad.strip()


@pytest.mark.parametrize("option", ["--ruff", "--ruff-format"])
def test_syntax_error_in_one_file(run, write, option):
    write("ok.py")
    write("bad.py", UNUSED_IMPORT + UNFORMATTED)
    write("broken.py", "def f(:\n")

    run(option).assert_outcomes(passed=1, failed=2)


@pytest.mark.parametrize("option", ["--ruff", "--ruff-format"])
@pytest.mark.parametrize(
    "output",
    [
        "",
        "[]",
        "bad.py would be reformatted",
        '[{"filename": "bad.py"}]',
        '[{"filename": "bad.py", "location": null}]',
        "--- other.py\n+++ other.py\n",
    ],
)
def test_output_that_the_plugin_does_not_know(run, write, pytester, option, output):
    # It can make the tests slow, but it can't make them pass.
    pytester.makeconftest(
        f"""
        import pytest_ruff

        collect_ignore = ["conftest.py"]
        run_ruff = pytest_ruff.run_ruff


        def run_with_other_output(args, path, config_file):
            failed, output = run_ruff(args, path, config_file)
            return failed, {output!r} if str(path).startswith("@") else output


        pytest_ruff.run_ruff = run_with_other_output
        """
    )
    write("bad.py", UNUSED_IMPORT + UNFORMATTED)
    write("ok.py")

    run(option).assert_outcomes(passed=1, failed=1)


def test_without_a_folder_for_temporary_files(run, write, pytester):
    pytester.makeconftest(
        """
        import tempfile

        collect_ignore = ["conftest.py"]
        tempfile.tempdir = "missing"
        """
    )
    write("bad.py", UNUSED_IMPORT)
    write("ok.py")

    run("--ruff").assert_outcomes(passed=1, failed=1)


def test_names_of_files(run, write, runs):
    names = ["with space", "ünïcode", "@at", "#hash", "-dash", "quote's", "{a}[b]$c"]
    for name in names:
        write(f"ok/{name}.py")
        write(f"bad/{name}.py", UNUSED_IMPORT + UNFORMATTED)

    result = run("--ruff", "--ruff-format")

    result.assert_outcomes(passed=2 * len(names), failed=2 * len(names))
    assert len(runs()) == 2 + 2 * len(names)


@pytest.mark.skipif(sys.platform == "win32", reason="no such names there")
def test_name_with_a_new_line(run, write):
    write("new\nline.py", UNUSED_IMPORT + UNFORMATTED)
    write("ok.py")

    run("--ruff", "--ruff-format").assert_outcomes(passed=2, failed=2)


@pytest.mark.skipif(sys.platform != "linux", reason="no such names elsewhere")
def test_name_that_is_not_utf_8(run, write):
    write(os.fsdecode(b"\xff.py"), UNUSED_IMPORT)
    write("ok.py")

    run("--ruff").assert_outcomes(passed=1, failed=1)


def test_more_files_than_a_command_line_can_have(run, write, runs):
    # The limit is 32,767 characters on Windows.
    for number in range(300):
        write(f"{number:0>110}.py")

    run("--ruff").assert_outcomes(passed=300)

    assert runs() == ["check"]


@pytest.mark.parametrize("setting", ["fix", "fix-only"])
def test_files_are_not_fixed(run, write, pytester, setting):
    write("ruff.toml", f"{setting} = true\n")
    write("bad.py", UNUSED_IMPORT)

    run("--ruff").assert_outcomes(failed=1)

    assert (pytester.path / "bad.py").read_text() == UNUSED_IMPORT


def test_format_without_lint(run, write):
    write("bad.py", UNUSED_IMPORT + UNFORMATTED)

    result = run("--ruff-format")

    result.assert_outcomes(failed=1)
    result.stdout.no_fnmatch_line("*F401*")


def test_stub_file(run, write):
    write("stub.pyi", UNUSED_IMPORT + UNFORMATTED)

    result = run("--ruff", "--ruff-format")

    result.assert_outcomes(failed=2)


def test_excluded_file(run, write):
    write("ruff.toml", 'extend-exclude = ["generated.py"]\n')
    write("generated.py", UNUSED_IMPORT + UNFORMATTED)

    result = run("--ruff", "--ruff-format")

    result.assert_outcomes(passed=2)


def test_marker(run, write):
    write("test_ok.py", "def test_ok():\n    pass\n")

    run("--ruff", "-m", "ruff").assert_outcomes(passed=1)
    run("--ruff", "-m", "not ruff").assert_outcomes(passed=1)


def test_config_file(run, write):
    write("narrow.toml", 'line-length = 20\n[lint]\nselect = ["E501"]\n')
    write("wide.py", "numbers = [1, 2, 3, 4, 5]\n")

    run("--ruff", "--ruff-format").assert_outcomes(passed=2)
    result = run("--ruff", "--ruff-format", "--ruff-config=narrow.toml")

    result.assert_outcomes(failed=2)


def test_failure_is_the_output_of_ruff(run, write, pytester):
    write("bad.py", UNUSED_IMPORT + UNFORMATTED)

    run("--ruff", "--ruff-format", "--junitxml=report.xml")

    report = ET.parse(pytester.path / "report.xml")
    lint, formatting = report.iter("failure")
    assert "`os` imported but unused" in lint.text
    assert "Error" not in lint.text
    assert "Found" not in lint.text
    assert formatting.text.splitlines()[0] == "File would be reformatted"
    assert "\n-x  =  1\n" in formatting.text
    assert "\n+x = 1" in formatting.text
    assert formatting.get("message") == "File would be reformatted"


def test_message_has_a_line_for_each_problem(run, write, pytester):
    write("bad.py", "import os\nimport sys\n")
    write("broken.py", "def f(:\n")

    run("--ruff", "--junitxml=report.xml")

    report = ET.parse(pytester.path / "report.xml")
    lint, syntax = (failure.get("message") for failure in report.iter("failure"))
    assert lint.split("\n") == [
        "1:8: F401 `os` imported but unused",
        "2:8: F401 `sys` imported but unused",
    ]
    # The name of the rule depends on the version of ruff.
    assert re.match(r"1:7: (SyntaxError:|invalid-syntax) Expected ", syntax)


def test_failure_has_every_line(run, write):
    # A form feed ends a line for str.splitlines(), but not for ruff.
    write("bad.py", (UNFORMATTED + "\f\n") * 5 + "last  =  1\n")

    result = run("--ruff-format")

    assert "+last = 1" in result.outlines


def test_failure_has_the_colors_of_ruff(run, write, pytester, monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("PY_COLORS", "1")  # pytester sets it to 0.
    write("bad.py", UNUSED_IMPORT)
    ruff = pytester.run(find_ruff_bin(), "check", "--output-format=full", "bad.py")
    assert "\x1b[" in ruff.outlines[0]

    result = run("--ruff")

    assert ruff.outlines[0] in result.outlines


def test_failure_with_xdist(run, write):
    write("bad.py", UNUSED_IMPORT)

    result = run("--ruff", "-n", "1")

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*F401*`os` imported but unused*"])
    # The last line of a traceback has it.
    result.stdout.no_fnmatch_line("*RuffError*")


@pytest.mark.parametrize("args", [[], ["-n", "1"]])
def test_summary_on_a_ci(run, write, monkeypatch, args):
    # pytest doesn't cut the messages of the summary there.
    monkeypatch.setenv("CI", "true")
    write("unformatted.py", UNFORMATTED)
    write("unused.py", UNUSED_IMPORT)

    result = run("--ruff", "--ruff-format", *args)

    title = result.stdout.str().index("short test summary info")
    summary = result.stdout.str()[title:].splitlines()[1:-1]
    assert [line.split(" - ")[0] for line in sorted(summary)] == [
        "FAILED unformatted.py::ruff-format",
        "FAILED unused.py::ruff",
    ]


def test_location_of_a_failure(run, write):
    write("unformatted.py", UNFORMATTED)
    write("unused.py", "x = 1\n\nimport os\n")

    result = run("--ruff", "--ruff-format", "--tb=line")

    result.stdout.fnmatch_lines(
        ["*unformatted.py:1: File would be reformatted", "*unused.py:3: 3:*"]
    )


def test_format_of_a_syntax_error(run, write):
    write("bad.py", "def f(:\n")

    result = run("--ruff-format")

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*Failed to parse*bad.py*"])


def test_run_a_test_by_its_id(run, write):
    write("bad.py", UNUSED_IMPORT + UNFORMATTED)

    result = run("--ruff", "--ruff-format")
    ids = re.findall(r"^FAILED (\S+)", result.stdout.str(), re.MULTILINE)

    assert len(ids) == 2
    for test_id in ids:
        run("--ruff", "--ruff-format", test_id).assert_outcomes(failed=1)


def test_title_of_a_failure(run, write):
    write("folder/bad.py", UNUSED_IMPORT + UNFORMATTED)

    result = run("--ruff", "--ruff-format")

    result.stdout.re_match_lines(
        [r"_+ \[ruff\] folder/bad.py _+", r"_+ \[ruff-format\] folder/bad.py _+"]
    )


def test_package_is_not_imported(run, write):
    write("package/__init__.py", 'raise RuntimeError("no database")\n')
    write("package/module.py", UNUSED_IMPORT)
    write("tests/test_module.py", "def test_module():\n    pass\n")

    result = run("--ruff")

    result.assert_outcomes(passed=3, failed=1)
    result.stdout.no_fnmatch_line("*no database*")


def test_package_is_not_imported_after_a_second_collection_finish(run, write):
    # `pytest -f`, of pytest-xdist, calls the hook twice.
    write(
        "conftest.py",
        """\
def pytest_runtestloop(session):
    session.config.hook.pytest_collection_finish(session=session)
""",
    )
    write("package/__init__.py", 'raise RuntimeError("no database")\n')
    write("package/module.py")

    run("--ruff").assert_outcomes(passed=3)


@pytest.mark.parametrize(
    "tests", [("test_a.py", "test_b.py"), ("a/test_a.py", "z/test_z.py")]
)
def test_package_with_tests_is_set_up_once(run, write, pytester, tests):
    for folder in ("package", "package/a", "package/z"):
        write(f"{folder}/__init__.py")
    write(
        "package/conftest.py",
        """\
import pytest


@pytest.fixture(scope="package")
def database():
    with open("log", "a") as log:
        log.write("start\\n")
""",
    )
    write("package/module.py")
    for test in tests:
        write(f"package/{test}", "def test(database):\n    pass\n")

    result = run("--ruff")

    result.assert_outcomes(passed=9)
    assert (pytester.path / "log").read_text() == "start\n"


def test_plugin_that_reads_the_fixtures_of_every_item(run, write):
    # pytest-docker-tools does it when a test fails.
    write(
        "conftest.py",
        """\
def pytest_runtest_makereport(item):
    assert "request" not in item.funcargs
""",
    )
    write("bad.py", UNUSED_IMPORT)

    run("--ruff").assert_outcomes(passed=1, failed=1)


def test_skipped_by_a_mark(run, write):
    write(
        "conftest.py",
        """\
import pytest


def pytest_collection_modifyitems(items):
    for item in items:
        item.add_marker(pytest.mark.skip)
""",
    )

    run("--ruff", "--ruff-format").assert_outcomes(skipped=2)


def test_without_legacy_paths(run, write):
    write("ok.py")

    run("--ruff", "-p", "no:legacypath").assert_outcomes(passed=1)
