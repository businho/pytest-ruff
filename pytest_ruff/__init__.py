import json
import os
import re
import tempfile
from pathlib import Path
from subprocess import PIPE, Popen

import pytest
from ruff.__main__ import find_ruff_bin

BATCHES_KEY = pytest.StashKey[dict[type, dict]]()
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
        super().__init__(message)
        self.problems = problems or [(1, message)]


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


def run_ruff_on_many(args, paths, config_file):
    """Run ruff once on files that can be too many for a command line."""
    with tempfile.TemporaryDirectory() as folder:
        argfile = Path(folder, "paths")
        argfile.write_text("\n".join(paths), encoding="utf-8")
        return run_ruff(args, f"@{argfile}", config_file)


def check_file(path, config_file, problems=None):
    failed, output = run_ruff(
        ["check", "--quiet", "--output-format=full"], path, config_file
    )
    if failed:
        raise RuffError(output, problems)


def format_file(path, config_file):
    failed, diff = run_ruff(["format", "--diff"], path, config_file)
    if failed:
        raise RuffError(f"{UNFORMATTED}\n{diff}", [(1, UNFORMATTED)])


class RuffItem(pytest.Item):
    name = "ruff"
    # The batch never fixes a file, which a configuration can ask for: each worker of
    # pytest-xdist has a batch with all the files.
    batch_args = (
        "check",
        "--no-fix",
        "--no-fix-only",
        "--quiet",
        "--output-format=json",
    )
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

    def runtest(self):
        problems = self.batch().get(str(self.path))
        # Only a file without problems is done. The others, and the ones that the
        # batch doesn't know, get a run of their own, which decides and has the text.
        if problems != []:
            self.handler(self.path, problems)

    def batch(self):
        """Return the problems in the files of all the items, from one run of ruff."""
        batches = self.session.stash.setdefault(BATCHES_KEY, {})
        kind = type(self)
        if kind not in batches:
            items = [item for item in self.session.items if type(item) is kind]
            batches[kind] = self.run_batch([str(item.path) for item in items])
        return batches[kind]

    def run_batch(self, paths):
        """Run ruff once on the files and return a list of problems for each one.

        A file that is not there needs a run of its own. ruff stops at a broken
        configuration, for example, which can be the one of a single folder.
        """
        problems = {path: [] for path in paths}
        try:
            failed, output = run_ruff_on_many(self.batch_args, paths, self._config_file)
            if failed:
                for path, *problem in self.read_batch(output):
                    problems[os.path.abspath(path)].append(problem)
        except (RuffError, OSError, LookupError, TypeError, ValueError):
            return {}
        if failed and not any(problems.values()):
            return {}
        return problems

    @staticmethod
    def read_batch(output):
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
        failure.reprtraceback.reprentries[0].lines = [f"{str(error).rstrip()}\n"]
        # The summary, the JUnit report and other plugins read these.
        lines, descriptions = zip(*error.problems)
        failure.reprcrash.message = "\n".join(descriptions).rstrip()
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
        without_colors = re.sub(r"\x1b\[[\d;]*m", "", output)
        for path in re.findall(r"^--- (.+)\n\+\+\+ \1$", without_colors, re.MULTILINE):
            yield path, 1, UNFORMATTED

    def handler(self, path, problems):
        return format_file(path, self._config_file)
