# Releasing IonBus Fintech

The distribution name on PyPI and the IonBus Conda channel is
`ionbus-fintech`. Python imports use `ionbus_fintech`. The checkout
itself is the package directory, as in the other IonBus repositories.

## Check a development build

Use Python 3.11 or later with the dependencies from `requirements.txt`.
Install `build` and `twine` for packaging. From the repository root, run

```bash
python -m unittest -q
python -m unittest tools.test_release -q
python -m build
python -m twine check --strict dist/*
```

The wheel and source archive land in `dist/`. Untagged checkouts use
`0.0.0` for local builds. The build writes an ignored `_version.py`.
When building a wheel from a source archive, setuptools uses the version
bundled in that archive.

To test a local Conda package, install `conda-build` and run

```bash
conda build conda-recipe -c ionbus -c conda-forge --no-anaconda-upload
```

The recipe builds a noarch Python package. It tests package imports and
checks the runtime version. Keep the recipe's runtime requirements in
sync with `requirements.txt`. The Conda package for the DuckDB Python
bindings is `python-duckdb`.

## Prepare a tagged release

Use [release.sh](release.sh) on macOS or Linux and
[release.bat](release.bat) on Windows. Activate a Pixi, Conda or virtual
environment with `ionbus-utils>=1.4.0.0`, `build`, `setuptools`, `wheel`,
`twine`, `conda-build`, and `anaconda-client`. Both scripts check that
`python` belongs to the active environment. Bash also supports an explicit
`ENV_NAME` override through the IonBus environment runner. To check the
active environment without building or tagging, run
`python tools/release_context.py`. Add `--current-tag` to print the
verified version of a tagged checkout.

Start on a clean `main` branch. Review the commits since the last tag.
To create a local tag using `ionbus_utils.git_utils.auto_generate_tag` and build
both distributions without publishing, run

```bash
./release.sh build --tag
```

Omit `--tag` when HEAD already has the intended numeric release tag.
Tag creation stops if HEAD already has a tag or the proposed version
exists locally. The helper verifies that the new tag is the only tag
on HEAD and matches the generated version. If verification fails after
creation, the helper leaves the local tag in place and prints the command
to delete it. Inspect the tag before deciding whether to remove it.

Each build and upload checks the version again. The scripts export it
as `GIT_DESCRIBE_TAG` and do not push commits or tags.

Keep generated Graphify updates separate from source changes for easier
review. The version calculator reads the latest commit subject, so put
the intended version marker on the commit you plan to tag.

| Mode | Action |
| --- | --- |
| `build-pip`, `build-conda` | Build one distribution locally |
| `build` | Build both distributions locally |
| `send-pip`, `send-conda` | Upload one existing build |
| `send` | Upload both existing builds |
| `all` | Build both distributions before uploading either |

Build modes clear previous build outputs. The scripts accept
`--any-branch` to override the branch check and `--allow-dirty` only
for a local `build-conda` without `--tag`.

## Publish

After reviewing the artifacts and configuring PyPI and Anaconda.org
credentials, run `./release.sh send` or `release.bat send`. The PyPI
upload selects only the wheel and source archive for the verified tag,
even if `dist/` contains older releases. Both scripts check the wheel's
runtime version and both archives' metadata against the tag. To repeat
these checks without uploading, run
`python tools/release_context.py --check-pip VERSION` with the current tag.
The source archive can use either `ionbus_fintech` or the older
`ionbus-fintech` spelling. If both exist for the same version, verification
stops so you can inspect them.

The Conda destination is the `ionbus` account. Push the reviewed branch
and tag separately.
