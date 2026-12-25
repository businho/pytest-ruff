import subprocess
import sys

import pytest

import pytest_ruff


def test_configure(mocker):
    config = mocker.Mock(
        cache={pytest_ruff.HISTKEY: mocker.sentinel.cache},
        option=mocker.Mock(ruff=True),
        stash=pytest.Stash(),
    )
    pytest_ruff.pytest_configure(config)
    assert config.stash[pytest_ruff.MTIMES_KEY] == mocker.sentinel.cache


def test_configure_without_ruff(mocker):
    config = mocker.Mock(
        option=mocker.Mock(ruff=False),
        stash=pytest.Stash(),
        # Mocking to `not hasattr(config, "cache")`.
        spec=["addinivalue_line", "option", "stash"],
    )
    pytest_ruff.pytest_configure(config)
    assert pytest_ruff.MTIMES_KEY not in config.stash


def test_check_file():
    with pytest.raises(pytest_ruff.RuffError, match=r"`os` imported but unused"):
        pytest_ruff.check_file("tests/assets/check_broken.py", None)


def test_format_file():
    with pytest.raises(pytest_ruff.RuffError, match=r"File would be reformatted"):
        pytest_ruff.format_file("tests/assets/format_broken.py", None)


@pytest.mark.parametrize("command", ["check", "format"])
@pytest.mark.parametrize(
    ("death", "status"), [("exit 101", "101"), ("kill -9 $$", "-9")]
)
def test_ruff_that_dies(mocker, tmp_path, command, death, status):
    ruff = tmp_path / "ruff"
    ruff.write_text(f"#!/bin/sh\necho an error >&2\necho an output\n{death}\n")
    ruff.chmod(0o755)
    mocker.patch("pytest_ruff.find_ruff_bin", return_value=str(ruff))
    function = getattr(pytest_ruff, f"{command}_file")

    with pytest.raises(pytest_ruff.RuffError) as error:
        function("tests/assets/ok.py", None)

    assert str(error.value).splitlines() == [
        "an error",
        "an output",
        f"ruff {command} exited with status {status}",
    ]


def test_pytest_ruff():
    out, _ = subprocess.Popen(
        [sys.executable, "-m", "pytest", "--ruff", "tests/assets/check_broken.py"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).communicate()
    out_utf8 = out.decode("utf-8")
    assert "`os` imported but unused" in out_utf8


def test_pytest_without_ruff_options():
    process = subprocess.Popen(
        [sys.executable, "-m", "pytest", "tests/assets/check_broken.py"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out, err = process.communicate()
    assert err.decode() == ""
    assert "no tests ran" in out.decode()
    assert process.returncode == pytest.ExitCode.NO_TESTS_COLLECTED


def test_pytest_ruff_format():
    out, err = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pytest",
            "--ruff",
            "--ruff-format",
            "tests/assets/format_broken.py",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).communicate()
    assert err.decode() == ""
    assert "File would be reformatted" in out.decode("utf-8")


def test_pytest_ruff_noformat():
    out, err = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pytest",
            "--ruff",
            "tests/assets/format_broken.py",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).communicate()
    assert err.decode() == ""
    assert "File would be reformatted" not in out.decode("utf-8")


def test_broken_ruff_config():
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pytest",
            "--ruff",
            "tests/assets/config_broken/empty.py",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out, err = process.communicate()
    assert err.decode() == ""
    assert "unknown field `broken`" in out.decode()


def test_custom_ruff_config():
    # fails with default
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pytest",
            "--ruff",
            "--ruff-format",
            "tests/assets/long_line.py",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out, err = process.communicate()
    assert err.decode() == ""
    assert "File would be reformatted" in out.decode("utf-8")

    # succeeds with custom
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pytest",
            "--ruff",
            "--ruff-format",
            "--ruff-config=tests/assets/long_line_config/ruff.toml",
            "tests/assets/long_line.py",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out, err = process.communicate()
    assert err.decode() == ""
    assert "tests/assets/long_line.py ." in out.decode()


def test_without_pytest_cache():
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pytest",
            "--ruff",
            "-pno:cacheprovider",
            "tests/assets/ok.py",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out, err = process.communicate()
    assert err.decode() == ""
    assert "tests/assets/ok.py ." in out.decode()
