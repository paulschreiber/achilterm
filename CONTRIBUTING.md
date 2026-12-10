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

The terminal emulator is also fed random output, 150 cases of each kind by
default. For a longer run, set ``ACHILTERM_FUZZ_CASES``, for example to 10000. A
failure names its case, such as ``0:tokens:20``, which
``ACHILTERM_FUZZ_ONLY=0:tokens:20`` runs alone.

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

Releasing
---------

A release is published to PyPI by ``.github/workflows/publish.yml``, which runs
the tests, builds the package and publishes it with trusted publishing, so that
no token is stored. Set this up once, for ``achilterm-ng``, on
[PyPI](https://pypi.org/manage/account/publishing/) with the environment
``pypi`` and on [TestPyPI](https://test.pypi.org/manage/account/publishing/)
with the environment ``testpypi``: the owner is ``paulschreiber``, the
repository ``achilterm`` and the workflow ``publish.yml``. Both environments
must exist in the repository's settings; ``pypi`` accepts only ``v*`` tags.

To try a release first, open the Actions tab on GitHub, choose "Publish to
PyPI", and run it on ``main``. It publishes to TestPyPI. To check the result in
a new virtual environment:

    $ python3 -m venv /tmp/try
    $ /tmp/try/bin/pip install --index-url https://test.pypi.org/simple/ \
        --extra-index-url https://pypi.org/simple/ achilterm-ng
    $ /tmp/try/bin/achilterm --version

TestPyPI refuses a version that it has, so to run it again, raise the version.

To release, create a GitHub release with the tag ``v`` and the version, such as
``v0.30``, from ``main``. The ``pypi`` environment then waits for approval.
