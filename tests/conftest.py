"""Pytest configuration and fixtures for astroeasy tests."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import numpy as np
import pytest

# The suite tests astroeasy, not this host's astrometry.net build: run against whatever solve-field is
# installed, as the suite always has. tests/test_solver_version.py clears this to test the pin itself;
# set ASTROEASY_ALLOW_UNPINNED_SOLVER=0 to run the whole suite strictly against the pinned release.
os.environ.setdefault("ASTROEASY_ALLOW_UNPINNED_SOLVER", "1")

from astroeasy import AstrometryConfig, Detection, ImageMetadata  # noqa: E402
from astroeasy.constants import AstrometryIndexSeries
from astroeasy.dotnet import runner as dotnet_runner
from astroeasy.runner import test_install

# Test data directory
TEST_DATA_DIR = Path(__file__).parent / "data"

# Astrometry.net index files (5200-LITE series). Override with
# ASTROEASY_TEST_INDICES if yours live elsewhere; tests needing indices skip
# themselves when the path holds no *.fits.
DEFAULT_INDICES_PATH = Path(
    os.environ.get("ASTROEASY_TEST_INDICES", "/stars/data/share/5000/5200-LITE")
)


def _check_local_install() -> bool:
    """Check if local astrometry.net is available."""
    try:
        return test_install(docker_image=None)
    except Exception:
        return False


def _check_docker_install(image: str = "astrometry-cli") -> bool:
    """Check if Docker astrometry.net is available."""
    try:
        return test_install(docker_image=image)
    except Exception:
        return False


def _check_indices_available(path: Path) -> bool:
    """Check if index files are available at the given path."""
    return path.exists() and any(path.glob("*.fits"))


# Pytest markers for conditional test skipping
requires_local_install = pytest.mark.skipif(
    not _check_local_install(),
    reason="Local astrometry.net installation not available",
)

requires_docker_install = pytest.mark.skipif(
    not _check_docker_install(),
    reason="Docker astrometry-cli image not available",
)

requires_indices = pytest.mark.skipif(
    not _check_indices_available(DEFAULT_INDICES_PATH),
    reason=f"Index files not available at {DEFAULT_INDICES_PATH}",
)

# The real-solver CI job (.github/workflows/real-solver.yml) sets this. There a real-solver test whose
# solver or index is missing fails instead of skipping, so the check cannot pass by running nothing.
REQUIRE_REAL_SOLVER = os.environ.get("ASTROEASY_REQUIRE_REAL_SOLVER") == "1"


def real_solver_needs(missing: bool, reason: str) -> pytest.MarkDecorator:
    """``skipif`` for a test that drives the real solver, except under ASTROEASY_REQUIRE_REAL_SOLVER=1."""
    if missing and REQUIRE_REAL_SOLVER:
        return pytest.mark.real_solver_missing(reason=reason)
    return pytest.mark.skipif(missing, reason=reason)


def pytest_runtest_setup(item: pytest.Item) -> None:
    mark = item.get_closest_marker("real_solver_missing")
    if mark is not None:
        pytest.fail(f"ASTROEASY_REQUIRE_REAL_SOLVER=1, but {mark.kwargs['reason']}", pytrace=False)


requires_real_solver = real_solver_needs(
    not _check_local_install(), "no solve-field of the pinned astrometry.net release is on the PATH"
)


@pytest.fixture
def docker_over_local_solver(monkeypatch):
    """The Docker backend's transport, with the container replaced by this host's solve-field: the
    command runs in the bind-mounted run directory, with the index path the container would see
    rewritten to the host's. Only the transport is stood in for; the solver is real."""
    real_run = subprocess.run

    def run(cmd, **kwargs):
        if cmd[0] != "docker":
            return real_run(cmd, **kwargs)
        mounts = {
            w.split("target=", 1)[1]: w.split("source=", 1)[1].split(",", 1)[0]
            for w in cmd
            if w.startswith("--mount=")
        }
        directory = Path(mounts["/home/starman"])
        cfg = directory / "astrometry.cfg"
        cfg.write_text(
            cfg.read_text().replace(
                "/usr/local/astrometry/data", mounts["/usr/local/astrometry/data"]
            )
        )
        image_at = next(i for i, w in enumerate(cmd) if not w.startswith("-") and i > 1)
        return real_run(cmd[image_at + 1 :], cwd=directory, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(dotnet_runner, "ensure_pinned_solver", lambda docker_image: None)


@pytest.fixture
def test_data_dir() -> Path:
    """Return the test data directory."""
    return TEST_DATA_DIR


@pytest.fixture
def sample_detections() -> list[Detection]:
    """Load sample detections from test data file."""
    data_file = TEST_DATA_DIR / "x_y_counts_1024_1024.txt"
    data = np.loadtxt(data_file, delimiter="\t", dtype=float)

    return [Detection(x=row[0], y=row[1], flux=row[2]) for row in data]


@pytest.fixture
def sample_metadata() -> ImageMetadata:
    """Return sample image metadata matching the test detections."""
    return ImageMetadata(width=1024, height=1024)


@pytest.fixture
def indices_path() -> Path:
    """Return the path to index files."""
    return DEFAULT_INDICES_PATH


@pytest.fixture
def local_config(indices_path: Path) -> AstrometryConfig:
    """Return a config for local astrometry.net execution."""
    return AstrometryConfig(
        indices_path=indices_path,
        indices_series=AstrometryIndexSeries.SERIES_5200_LITE,
        docker_image=None,
        cpulimit_seconds=60,
    )


@pytest.fixture
def docker_config(indices_path: Path) -> AstrometryConfig:
    """Return a config for Docker astrometry.net execution."""
    return AstrometryConfig(
        indices_path=indices_path,
        indices_series=AstrometryIndexSeries.SERIES_5200_LITE,
        docker_image="astrometry-cli",
        cpulimit_seconds=60,
    )


@pytest.fixture
def minimal_detections() -> list[Detection]:
    """Return a minimal set of detections (too few to solve)."""
    return [
        Detection(x=100.0, y=200.0, flux=1000.0),
        Detection(x=500.0, y=300.0, flux=800.0),
    ]
