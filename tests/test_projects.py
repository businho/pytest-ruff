"""Each test makes a small project and runs pytest on it, in a process of its own."""

import re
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
        file.write_text(text)

    return write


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
    # The first lines, because pytest can cut the message in the report.
    assert lint.get("message").splitlines()[:2] == lint.text.splitlines()[:2]
    assert not lint.get("message").endswith("\n")
    assert formatting.text.splitlines()[0] == "File would be reformatted"
    assert "\n-x  =  1\n" in formatting.text
    assert "\n+x = 1" in formatting.text
    assert formatting.get("message") == "File would be reformatted"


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
    write("bad.py", UNFORMATTED)

    result = run("--ruff-format", *args)

    result.stdout.fnmatch_lines(["FAILED bad.py::ruff-format*"])
    assert result.outlines.count("+x = 1") == 1


def test_location_of_a_failure(run, write):
    write("bad.py", UNFORMATTED)

    result = run("--ruff-format", "--tb=line")

    result.stdout.fnmatch_lines(["*bad.py:1: File would be reformatted"])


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
