from subprocess import PIPE, Popen

import pytest
from ruff.__main__ import find_ruff_bin

HISTKEY = "ruff/mtimes"
MTIMES_KEY = pytest.StashKey[dict[str, float]]()


def pytest_addoption(parser):
    group = parser.getgroup("general")
    group.addoption("--ruff", action="store_true", help="enable checking with ruff")
    group.addoption(
        "--ruff-format", action="store_true", help="enable format checking with ruff"
    )
    group.addoption(
        "--ruff-config",
        action="store",
        type=str,
        help="uses custom ruff config file",
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "ruff: Tests which run ruff.")

    if not config.option.ruff or not hasattr(config, "cache"):
        return

    config.stash[MTIMES_KEY] = config.cache.get(HISTKEY, {})


def pytest_collect_file(file_path, parent):
    config = parent.config
    if not config.option.ruff:
        return

    if file_path.suffix != ".py":
        return

    return RuffFile.from_parent(parent, path=file_path)


def pytest_sessionfinish(session, exitstatus):
    config = session.config

    if not config.option.ruff or not hasattr(config, "cache"):
        return

    # Update cache only in pytest-xdist controller.
    # It works fine if pytest-xdist is not being used.
    if not hasattr(config, "workerinput"):
        cache = config.cache.get(HISTKEY, {})
        cache.update(config.stash[MTIMES_KEY])
        config.cache.set(HISTKEY, cache)


class RuffError(Exception):
    pass


class RuffFile(pytest.File):
    def collect(self):
        collection = []
        config_file = None
        if self.config.option.ruff_config:
            config_file = self.config.option.ruff_config
        if self.config.option.ruff:
            collection.append(
                RuffItem.from_parent(self, name="ruff", config_file=config_file)
            )
        if self.config.option.ruff_format:
            collection.append(
                RuffFormatItem.from_parent(
                    self, name="ruff::format", config_file=config_file
                )
            )
        return collection


def check_file(path, config_file):
    ruff = find_ruff_bin()
    command = [
        ruff,
        "check",
        path,
        "--quiet",
        "--output-format=full",
        "--force-exclude",
    ]
    if config_file:
        command.append(f"--config={config_file}")
    child = Popen(command, stdout=PIPE, stderr=PIPE)
    stdout, stderr = child.communicate()

    if child.returncode == 1:
        raise RuffError(stdout.decode())

    if child.returncode == 2:
        raise RuffError(stderr.decode())


def format_file(path, config_file):
    ruff = find_ruff_bin()
    command = [ruff, "format", path, "--quiet", "--check", "--force-exclude"]
    if config_file:
        command.append(f"--config={config_file}")
    with Popen(command) as child:
        pass

    if child.returncode == 1:
        raise RuffError("File would be reformatted")

    if child.returncode == 2:
        raise RuffError("Ruff terminated abnormally")


def pytest_exception_interact(node, call, report):
    if isinstance(call.excinfo.value, RuffError):
        report.longrepr = str(call.excinfo.value)


class RuffItem(pytest.Item):
    name = "ruff"

    def __init__(self, *k, config_file, **kwargs):
        super().__init__(*k, **kwargs)
        self.add_marker("ruff")
        self._config_file = config_file

    def setup(self):
        ruffmtimes = self.config.stash.get(MTIMES_KEY, None)
        self._ruffmtime = self.fspath.mtime()
        if ruffmtimes:
            old = ruffmtimes.get(str(self.fspath))
            if old == self._ruffmtime:
                pytest.skip("file previously passed ruff checks")

    def runtest(self):
        self.handler(path=self.fspath)

        ruffmtimes = self.config.stash.get(MTIMES_KEY, None)
        if ruffmtimes:
            ruffmtimes[str(self.fspath)] = self._ruffmtime

    def reportinfo(self):
        return (self.fspath, None, "")

    def handler(self, path):
        return check_file(path, self._config_file)


class RuffFormatItem(RuffItem):
    name = "ruff::format"

    def handler(self, path):
        return format_file(path, self._config_file)
