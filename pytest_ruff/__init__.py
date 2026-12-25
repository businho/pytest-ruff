import json
import os
import re
import tempfile
from pathlib import Path
from subprocess import PIPE, Popen

import pytest
from ruff.__main__ import find_ruff_bin

BATCHES_KEY = pytest.StashKey[dict[tuple, dict]]()
# A configuration can ask ruff to fix the files, but a test only checks them.
CHECK = ("check", "--no-fix", "--no-fix-only")
UNFORMATTED = "File would be reformatted"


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


class RuffError(Exception):
    """What ruff said, and the line and a description of each problem, for a summary."""

    def __init__(self, message, problems=None):
        super().__init__(message.rstrip())
        self.problems = problems or [(1, str(self))]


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


def config_folder(path):
    """Return the nearest folder with a file that can have a configuration of ruff."""
    for folder in path.parents:
        for name in (".ruff.toml", "ruff.toml", "pyproject.toml"):
            if os.path.isfile(os.path.join(folder, name)):
                return folder


def file_version(path):
    """Return a key that is another one after a test changes the file."""
    return str(path), path.stat().st_mtime_ns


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


def run_ruff_on_many(args, paths, config_file):
    """Run ruff once on files that can be too many for a command line."""
    with tempfile.TemporaryDirectory() as folder:
        argfile = Path(folder, "paths")
        argfile.write_bytes(os.fsencode("\n".join(paths)))
        return run_ruff(args, f"@{argfile}", config_file)


def check_file(path, config_file, problems=None):
    failed, output = run_ruff(
        [*CHECK, "--quiet", "--output-format=full"], path, config_file
    )
    if failed:
        raise RuffError(output, problems)


def format_file(path, config_file):
    failed, diff = run_ruff(["format", "--diff"], path, config_file)
    if failed:
        raise RuffError(f"{UNFORMATTED}\n{diff}", [(1, UNFORMATTED)])


class RuffItem(pytest.Item):
    name = "ruff"
    batch_args = (*CHECK, "--output-format=json")
    # The packages that pytest doesn't set up for this item.
    left_out = frozenset()

    def __init__(self, *k, config_file, **kwargs):
        super().__init__(*k, **kwargs)
        self.add_marker("ruff")
        self._config_file = config_file
        # Only files with the same configuration share a batch, because in one run ruff
        # can use the configuration of a folder for the files of another.
        self._group = type(self), config_file, config_folder(self.path)
        # Some plugins read the fixtures of every item, not only of functions.
        self.funcargs = {}

    def listchain(self):
        return [node for node in super().listchain() if node not in self.left_out]

    def runtest(self):
        problems = self.batch().get(file_version(self.path))
        # The batch can only say that a file is fine. Any other file, or one that changed
        # after it, gets a run of its own, which decides and has the whole text.
        if problems != []:
            self.handler(self.path, problems)

    def batch(self):
        """Return the problems in the files of the group, from one run of ruff."""
        batches = self.session.stash.setdefault(BATCHES_KEY, {})
        if self._group not in batches:
            # If pytest-timeout stops the run, the next test doesn't repeat it.
            batches[self._group] = {}
            items = [item for item in self.session.items if isinstance(item, RuffItem)]
            paths = [item.path for item in items if item._group == self._group]
            batches[self._group] = self.run_batch(paths)
        return batches[self._group]

    def run_batch(self, paths):
        """Run ruff once on the files and return a list of problems for each one.

        Return nothing if that is not clear. For example, a syntax error in one file
        stops "ruff format".
        """
        try:
            # ruff gets a list with a path in each line.
            files = {str(p): file_version(p) for p in paths if "\n" not in str(p)}
            problems = {file: [] for file in files.values()}
            failed, output = run_ruff_on_many(self.batch_args, files, self._config_file)
            if failed:
                for path, *problem in self.read_batch(output):
                    problems[files[os.path.abspath(path)]].append(problem)
        except (RuffError, OSError, LookupError, TypeError, ValueError):
            return {}
        if failed and not any(problems.values()):
            return {}
        return problems

    @staticmethod
    def read_batch(output):
        """Yield the path, the line and a description of each problem."""
        for problem in json.loads(output):
            row, column = problem["location"]["row"], problem["location"]["column"]
            # Old versions of ruff have no code for a syntax error.
            code = f"{problem['code']} " if problem["code"] else ""
            yield (
                problem["filename"],
                row,
                f"{row}:{column}: {code}{problem['message']}",
            )

    def repr_failure(self, excinfo):
        error = excinfo.value
        if not isinstance(error, RuffError):
            return super().repr_failure(excinfo)

        # In the other styles pytest can color the text as if it was Python.
        failure = excinfo.getrepr(style="native")
        failure.reprtraceback.reprentries[0].lines = [f"{error}\n"]
        # The summary, the JUnit report and other plugins read these.
        lines, descriptions = zip(*error.problems)
        failure.reprcrash.message = "\n".join(descriptions)
        failure.reprcrash.path = str(self.path)
        failure.reprcrash.lineno = lines[0]
        return failure

    def reportinfo(self):
        # pytest needs a line, even if it is the first one, to report a skipped test.
        return (self.path, 0, f"[{self.name}] {self.parent.nodeid}")

    def handler(self, path, problems):
        return check_file(path, self._config_file, problems)


class RuffFormatItem(RuffItem):
    name = "ruff-format"
    batch_args = ("format", "--diff")

    @staticmethod
    def read_batch(output):
        # The diff of each file starts with its path in two lines.
        diff = re.sub(r"\x1b\[[\d;]*m", "", output)
        for path in re.findall(r"^--- (.+)\n\+\+\+ \1$", diff, re.MULTILINE):
            yield path, 1, UNFORMATTED

    def handler(self, path, problems):
        return format_file(path, self._config_file)
