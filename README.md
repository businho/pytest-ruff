# pytest-ruff

A pytest plugin to run [ruff](https://pypi.org/project/ruff/).

## Installation

```shell
pip install pytest-ruff
```

## Usage

```shell
pytest --ruff --ruff-format
```

* `--ruff` adds a test for each file, which fails when `ruff check` finds a problem in it.
* `--ruff-format` adds a test for each file, which fails when `ruff format` would change it, and shows the diff.
* `--ruff-config=path/to/ruff.toml` makes both use this configuration file.

`--ruff` and `--ruff-format` also work alone. `-m ruff` runs only these tests, and `-m "not ruff"` runs all the others.

ruff runs once for all the files with the same nearest `pyproject.toml` or `ruff.toml`. Each file that doesn't pass in that run gets one of its own. With pytest-xdist, each worker does this.

## Configuration

You can override ruff configuration options by placing a `pyproject.toml` or `ruff.toml` file in your project directory, like when using standalone ruff.

The plugin checks the `.py` and `.pyi` files that pytest finds, except the ones that ruff is configured to exclude. The `include` setting of ruff has no effect here, because ruff gets each file by its name. Neither does `fix`, because a test never changes your files. If `testpaths` only has the folder of the tests, add the folder of the source code to it:

```toml
[tool.pytest.ini_options]
addopts = "--ruff --ruff-format"
testpaths = ["src", "tests"]
```

To check a file, the plugin doesn't import it, nor the package that it is in when the package has no tests. pytest itself imports a `.py` file that you name in the command line, to look for tests in it.

## License

Distributed under the terms of the `MIT` license, `pytest-ruff` is free and open source software.
