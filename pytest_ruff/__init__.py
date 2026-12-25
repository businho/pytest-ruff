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
    option = parent.config.option
    if not (option.ruff or option.ruff_format):
        return

    if file_path.suffix not in (".py", ".pyi"):
        return

    return RuffFile.from_parent(parent, path=file_path)


def pytest_collection_finish(session):
    """Leave the packages without tests out of the setup of the ruff items.

    pytest sets up every parent of an item, and to set up a package is to import
    its __init__.py, which can need what is not there to check a file. A package
    with tests stays, because pytest tears down the fixtures of a package before
    an item that is not in it.
    """
    with_tests = set()
    for item in session.items:
        if not isinstance(item, RuffItem):
            with_tests.update(item.listchain())
    for item in session.items:
        if isinstance(item, RuffItem):
            # The whole chain. item.listchain() lacks what a previous call of this
            # hook left out, and "pytest -f" calls it twice.
            item.left_out = {
                node
                for node in pytest.Item.listchain(item)
                if isinstance(node, pytest.Package) and node not in with_tests
            }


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
    """What ruff said, and the details that are too long for a summary."""

    def __init__(self, message, details=""):
        super().__init__(message)
        self.details = details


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
                    self, name="ruff-format", config_file=config_file
                )
            )
        return collection


def run_ruff(args, path, config_file):
    """Run ruff on a file and return if it found a problem, and its output."""
    command = [find_ruff_bin(), *args, path, "--force-exclude"]
    if config_file:
        command.append(f"--config={config_file}")
    child = Popen(command, stdout=PIPE, stderr=PIPE)
    stdout, stderr = (output.decode() for output in child.communicate())

    if child.returncode not in (0, 1):
        # The status is the last line, because a summary can have only the first one.
        raise RuffError(
            f"{stderr}{stdout}ruff {args[0]} exited with status {child.returncode}"
        )

    return child.returncode == 1, stdout


def check_file(path, config_file):
    failed, output = run_ruff(
        ["check", "--quiet", "--output-format=full"], path, config_file
    )
    if failed:
        raise RuffError(output)


def format_file(path, config_file):
    failed, diff = run_ruff(["format", "--diff"], path, config_file)
    if failed:
        raise RuffError("File would be reformatted", diff)


class RuffItem(pytest.Item):
    name = "ruff"
    # The packages that pytest doesn't set up for this item.
    left_out = frozenset()

    def __init__(self, *k, config_file, **kwargs):
        super().__init__(*k, **kwargs)
        self.add_marker("ruff")
        self._config_file = config_file
        # Some plugins read the fixtures of every item, not only of functions.
        self.funcargs = {}

    def listchain(self):
        return [node for node in super().listchain() if node not in self.left_out]

    def setup(self):
        ruffmtimes = self.config.stash.get(MTIMES_KEY, None)
        self._ruffmtime = self.path.stat().st_mtime
        if ruffmtimes:
            old = ruffmtimes.get(str(self.path))
            if old == self._ruffmtime:
                pytest.skip("file previously passed ruff checks")

    def runtest(self):
        self.handler(path=self.path)

        ruffmtimes = self.config.stash.get(MTIMES_KEY, None)
        if ruffmtimes:
            ruffmtimes[str(self.path)] = self._ruffmtime

    def repr_failure(self, excinfo):
        error = excinfo.value
        if not isinstance(error, RuffError):
            return super().repr_failure(excinfo)

        # In the other styles pytest can color the text as if it was Python.
        failure = excinfo.getrepr(style="native")
        text = f"{error}\n{error.details}".rstrip()
        failure.reprtraceback.reprentries[0].lines = [f"{text}\n"]
        # The summary, the JUnit report and other plugins read these.
        failure.reprcrash.message = str(error).rstrip()
        failure.reprcrash.path = str(self.path)
        failure.reprcrash.lineno = 1
        return failure

    def reportinfo(self):
        # pytest needs a line, even if it is the first one, to report a skipped test.
        return (self.path, 0, f"[{self.name}] {self.parent.nodeid}")

    def handler(self, path):
        return check_file(path, self._config_file)


class RuffFormatItem(RuffItem):
    name = "ruff-format"

    def handler(self, path):
        return format_file(path, self._config_file)
