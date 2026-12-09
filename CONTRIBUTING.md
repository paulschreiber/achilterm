Contributing
============

Development uses [uv](https://docs.astral.sh/uv/). To get the source and set
up an environment with the development tools:

    $ git clone https://github.com/paulschreiber/achilterm.git
    $ cd achilterm
    $ uv sync

To run the development version:

    $ uv run achilterm

To run the tests:

    $ uv run pytest

The terminal page's JavaScript has its own tests, which need Node 22 or newer:

    $ node --test "tests/js/*.test.js"

To lint the code and check its formatting:

    $ uv run ruff check .
    $ uv run ruff format --check .

To run these and the other checks, including ESLint and Prettier for the
JavaScript:

    $ uv run pre-commit run --all-files

To run them automatically before each commit:

    $ uv run pre-commit install

After changing dependencies in ``pyproject.toml``, update ``uv.lock`` with
``uv lock`` and commit both files.

The version number is set in ``pyproject.toml``. To change it, run
``uv version`` with the new number, which also updates ``uv.lock``, and
update the man page and [CHANGELOG.md](CHANGELOG.md).
