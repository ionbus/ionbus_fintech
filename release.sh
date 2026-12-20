#!/usr/bin/env bash
set -euo pipefail

MODE="${1:-build-pip}"
TAG_FLAG=""
ANY_BRANCH=""
ALLOW_DIRTY=""
RELEASE_TAG=""

usage() {
  echo "Activate a Pixi, Conda, or virtual environment before releasing."
  echo "Usage: $0 [all|build|send|build-pip|send-pip|build-conda|send-conda]"
  echo "          [--tag] [--any-branch] [--allow-dirty]"
  echo "  all: build both distributions before uploading either"
  echo "  build: build pip and conda artifacts locally"
  echo "  send: upload pip and conda artifacts"
  echo "  build-pip: build pip artifacts only"
  echo "  send-pip: upload pip artifacts only"
  echo "  build-conda: build conda artifacts only"
  echo "  send-conda: upload conda artifacts only"
  echo "  --tag: create and verify a new local git tag before running"
  echo "  --any-branch: skip the main-branch check"
  echo "  --allow-dirty: allow only build-conda to build a local test artifact"
}

for arg in "$@"; do
  case "$arg" in
    -h|--help|help) usage; exit 0 ;;
  esac
done

for arg in "${@:2}"; do
  case "$arg" in
    --tag)        TAG_FLAG="--tag" ;;
    --any-branch) ANY_BRANCH="--any-branch" ;;
    --allow-dirty) ALLOW_DIRTY="--allow-dirty" ;;
    *)
      usage
      exit 2
      ;;
  esac
done

# Preserve the optional named-environment override for existing automation.
if [[ -n "${ENV_NAME:-}" ]]; then
  runner="$HOME/bin/python_env_management/run_env.sh"
  if [[ ! -x "$runner" ]]; then
    echo "ERROR: ENV_NAME requires $runner" >&2
    exit 1
  fi
  exec env -u ENV_NAME -u VIRTUAL_ENV "$runner" "$ENV_NAME" bash "$0" "$@"
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONDA_BLD_DIR="$(dirname "$ROOT_DIR")/$(basename "$ROOT_DIR")_conda-bld"
cd "$ROOT_DIR"

case "$MODE" in
  all|build|send|build-pip|send-pip|build-conda|send-conda)
    ;;
  *)
    usage
    exit 2
    ;;
esac

if [[ -n "$ALLOW_DIRTY" && "$MODE" != "build-conda" ]]; then
  echo "ERROR: --allow-dirty is only supported with build-conda." >&2
  exit 2
fi
if [[ -n "$ALLOW_DIRTY" && -n "$TAG_FLAG" ]]; then
  echo "ERROR: --allow-dirty cannot be combined with --tag." >&2
  exit 2
fi

verify_main_branch() {
  local branch
  branch="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
  if [[ "$branch" != "main" ]]; then
    echo "ERROR: not on main branch (currently on '$branch'). Use --any-branch to override."
    exit 1
  fi
}

verify_clean_tree() {
  if [[ -n "$(git status --porcelain)" ]]; then
    echo "ERROR: release requires a clean git tree." >&2
    git status --short >&2
    exit 1
  fi
}

get_conda_build_exe() {
  if command -v conda-build >/dev/null; then
    command -v conda-build
  elif command -v conda >/dev/null; then
    echo conda
  else
    echo "ERROR: conda-build and conda are missing from PATH" >&2
    return 1
  fi
}

get_anaconda_exe() {
  command -v anaconda || {
    echo "ERROR: anaconda-client is missing from PATH" >&2
    return 1
  }
}

get_conda_output_path() {
  local conda_build_exe

  conda_build_exe="$(get_conda_build_exe)"
  if [[ "$conda_build_exe" == "conda" ]]; then
    conda build conda-recipe -c ionbus -c conda-forge --croot "$CONDA_BLD_DIR" --output | tail -n 1
  else
    "$conda_build_exe" conda-recipe -c ionbus -c conda-forge --croot "$CONDA_BLD_DIR" --output | tail -n 1
  fi
}

cleanup_pip_artifacts() {
  rm -rf build dist
  find . -maxdepth 1 -name "*.egg-info" -exec rm -rf {} +
}

cleanup_conda_artifacts() {
  rm -rf "$CONDA_BLD_DIR"
}

ensure_release_context() {
  if [[ -z "$ALLOW_DIRTY" ]]; then
    verify_clean_tree
  else
    echo "WARNING: building local conda test artifact from a dirty tree." >&2
  fi
  local current
  current="$(python tools/release_context.py --current-tag)"
  if [[ -n "$RELEASE_TAG" && "$current" != "$RELEASE_TAG" ]]; then
    echo "ERROR: expected HEAD tag '$RELEASE_TAG' but found '$current'" >&2
    exit 1
  fi
  RELEASE_TAG="$current"
  export GIT_DESCRIBE_TAG="$RELEASE_TAG"
}

build_pip_artifacts() {
  local tag

  ensure_release_context
  cleanup_pip_artifacts
  tag="$RELEASE_TAG"

  if python -c "import build" >/dev/null 2>&1; then
    if ! python -m build --no-isolation --skip-dependency-check; then
      python setup.py sdist bdist_wheel
    fi
  else
    python setup.py sdist bdist_wheel
  fi

  python tools/release_context.py --check-pip "$tag"
  echo "Built pip artifacts in: $ROOT_DIR/dist"
}

build_conda_artifacts() {
  local tag conda_build_exe conda_output_path

  ensure_release_context
  cleanup_conda_artifacts
  tag="$RELEASE_TAG"
  export GIT_DESCRIBE_TAG="$tag"

  conda_build_exe="$(get_conda_build_exe)"
  conda_output_path="$(get_conda_output_path)"
  if [[ "$conda_build_exe" == "conda" ]]; then
    conda build conda-recipe -c ionbus -c conda-forge --croot "$CONDA_BLD_DIR" --no-anaconda-upload
  else
    "$conda_build_exe" conda-recipe -c ionbus -c conda-forge --croot "$CONDA_BLD_DIR" --no-anaconda-upload
  fi
  if [[ ! -f "$conda_output_path" ]]; then
    echo "ERROR: expected conda artifact was not created: $conda_output_path"
    exit 1
  fi
  echo "Built conda artifact: $conda_output_path"
}

send_pip_artifacts() {
  ensure_release_context
  python tools/release_context.py --upload-pip "$RELEASE_TAG"
}

send_conda_artifacts() {
  local tag conda_output_path anaconda_exe

  ensure_release_context
  tag="$RELEASE_TAG"
  conda_output_path="$(get_conda_output_path)"
  if [[ ! -f "$conda_output_path" ]]; then
    echo "ERROR: expected conda artifact is missing: $conda_output_path"
    exit 1
  fi

  anaconda_exe="$(get_anaconda_exe)"
  "$anaconda_exe" -s anaconda.org upload -u ionbus "$conda_output_path"
}

build_release() {
  build_pip_artifacts
  build_conda_artifacts

  echo
  echo "Version/tag used: $RELEASE_TAG"
}

send_release() {
  send_pip_artifacts
  send_conda_artifacts
}

all_release() {
  build_release
  send_release
}

maybe_tag_release() {
  if [[ "$TAG_FLAG" == "--tag" ]]; then
    verify_clean_tree
    python tools/release_context.py --tag
  fi
}

if ! command -v python >/dev/null; then
  echo "ERROR: Activate a Python environment before releasing." >&2
  exit 1
fi
python tools/release_context.py
if [[ -z "$ANY_BRANCH" ]]; then
  verify_main_branch
fi

maybe_tag_release

case "$MODE" in
  build)
    build_release
    ;;
  send)
    send_release
    ;;
  build-pip)
    build_pip_artifacts
    ;;
  build-conda)
    build_conda_artifacts
    ;;
  send-pip)
    send_pip_artifacts
    ;;
  send-conda)
    send_conda_artifacts
    ;;
  all)
    all_release
    ;;
esac
