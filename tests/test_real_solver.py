"""Solve and verify with the real solver, against an index built for the test.

Every other test of the verify step stands a script in for ``solve-field``. These run the pinned
astrometry.net release itself, so they check what the stand-in cannot: that the release astroeasy pins
still solves, still verifies a map it is given, and still replaces a map it cannot confirm.

No index files are needed. A synthetic catalog of 3000 stars is indexed with astrometry.net's own
``build-astrometry-index`` (well under a second), and the detections are that catalog projected
through a known map. The real-solver CI job (``.github/workflows/real-solver.yml``) runs these with
``ASTROEASY_REQUIRE_REAL_SOLVER=1``, which turns a missing solver into a failure instead of a skip.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from astropy.table import Table
from astropy.wcs import WCS

from astroeasy import (
    AstrometryConfig,
    Detection,
    ImageMetadata,
    Verification,
    WCSResult,
    solve_field,
)

from .conftest import real_solver_needs, requires_real_solver

SIZE = 1024
SCALE_DEG = 3.0 / 3600  # 3"/px: a 0.85 degree field
RA0, DEC0 = 150.0, 20.0

pytestmark = [
    requires_real_solver,
    real_solver_needs(
        shutil.which("build-astrometry-index") is None,
        "astrometry.net's build-astrometry-index is not on the PATH",
    ),
]


def truth_map(ra: float = RA0, dec: float = DEC0) -> WCS:
    m = WCS(naxis=2)
    m.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    m.wcs.crval = [ra, dec]
    m.wcs.crpix = [SIZE / 2 + 0.5, SIZE / 2 + 0.5]
    m.wcs.cd = [[-SCALE_DEG, 0.0], [0.0, SCALE_DEG]]
    return m


def as_result(m: WCS) -> WCSResult:
    return WCSResult.from_fits_header(dict(m.to_header(), IMAGEW=SIZE, IMAGEH=SIZE))


@pytest.fixture(scope="module")
def field(tmp_path_factory) -> tuple[list[Detection], Path]:
    """Detections of a synthetic star field, and an index built from the same catalog."""
    root = tmp_path_factory.mktemp("real-solver")
    rng = np.random.default_rng(1)
    n = 3000
    ra = RA0 + rng.uniform(-1.5, 1.5, n) / np.cos(np.radians(DEC0))
    dec = DEC0 + rng.uniform(-1.5, 1.5, n)
    mag = rng.uniform(8.0, 14.0, n)
    Table({"RA": ra, "DEC": dec, "MAG": mag}).write(root / "catalog.fits")

    indices = root / "indices"
    indices.mkdir()
    built = subprocess.run(
        [
            "build-astrometry-index",
            "-i", str(root / "catalog.fits"),
            "-e", "1",
            "-o", str(indices / "index-9901.fits"),
            "-P", "6",
            "-S", "MAG",
            "-E",
            "-I", "9901",
        ],
        capture_output=True,
        text=True,
    )  # fmt: skip
    assert built.returncode == 0, built.stdout[-2000:] + built.stderr[-2000:]

    # solve-field reads x/y the FITS way, from 1: project with origin 1.
    x, y = truth_map().wcs_world2pix(ra, dec, 1)
    inside = (x > 5) & (x < SIZE - 5) & (y > 5) & (y < SIZE - 5)
    detections = [
        Detection(x=float(a), y=float(b), flux=float(10 ** (-0.4 * (m - 20.0))))
        for a, b, m in zip(x[inside], y[inside], mag[inside], strict=True)
    ]
    assert len(detections) > 200
    return detections, indices


def solve(field, transport: str, request, given: WCSResult | None = None, **config):
    """Solve the field through the local or the Docker backend, from scratch or from ``given``."""
    detections, indices = field
    docker_image = None
    if transport == "docker":
        request.getfixturevalue("docker_over_local_solver")
        docker_image = "astrometry-cli"
    return solve_field(
        detections,
        ImageMetadata(width=SIZE, height=SIZE),
        AstrometryConfig(
            indices_path=indices, cpulimit_seconds=30, docker_image=docker_image, **config
        ),
        existing_wcs=given,
    )


def max_error_px(result) -> float:
    """Largest distance, in pixels, between the solution and the truth over a 3x3 grid of the frame."""
    grid = np.array([[a, b] for a in (256.0, 512.0, 768.0) for b in (256.0, 512.0, 768.0)])
    sky = result.wcs.to_astropy_wcs().all_pix2world(grid, 1)
    back = truth_map().all_world2pix(sky, 1)
    return float(np.hypot(*(back - grid).T).max())


TRANSPORTS = pytest.mark.parametrize("transport", ["local", "docker"])


@TRANSPORTS
def test_a_fresh_solve_is_verified_and_lands_on_the_truth(field, transport, request):
    result = solve(field, transport, request)
    assert result.success
    assert result.verification is Verification.VERIFIED
    assert max_error_px(result) < 0.05


@TRANSPORTS
def test_with_the_verify_step_off_a_fresh_solve_says_not_run(field, transport, request):
    result = solve(field, transport, request, verify_solution=False)
    assert result.success
    assert result.verification is Verification.NOT_RUN
    assert max_error_px(result) < 0.05


@TRANSPORTS
def test_the_true_map_supplied_is_verified(field, transport, request):
    result = solve(field, transport, request, as_result(truth_map()))
    assert result.success
    assert result.verification is Verification.VERIFIED
    assert max_error_px(result) < 0.05


@TRANSPORTS
def test_a_map_a_degree_off_is_replaced_not_verified(field, transport, request):
    result = solve(field, transport, request, as_result(truth_map(dec=DEC0 + 1.0)))
    assert result.verification is not Verification.VERIFIED
    # The field is indexed, so the blind solve that follows the failed map finds it: a replacement.
    assert result.success
    assert result.verification is Verification.REPLACED
    assert max_error_px(result) < 0.05
