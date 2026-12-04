"""A verify step counts only on what THIS attempt found, and says which of three things it found.

``solve-field --verify <map>`` exits 0 whether or not it confirmed anything. When it finds no solution it
writes nothing, so whatever an earlier step left in the run directory (the first-pass ``.wcs``,
``.match``, ``.solved``) still looked like a result. And when the map it was given fails, astrometry.net
goes on to solve the field blind; a fresh solution can therefore be the map that was given, or another
one. Through 1.3.0 a zero exit was read as "verified" either way, and the local backend did not run the
verify step at all for a map the caller supplied, because it looked for a ``.match`` the caller never has.

Now the earlier solution is set aside before the verify step runs, and the step's own outputs decide:

- ``VERIFIED``: it found the field of the map it was given (its re-tweak can move it a few pixels).
- ``REPLACED``: it found a solution, but of another field: a replacement, not a confirmation.
- ``UNVERIFIED``: it found nothing. After a fresh solve the first-pass solution is returned as it was,
  labelled so; for a map the caller supplied there is nothing to return, and the solve fails.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits
from astropy.wcs import WCS

from astroeasy import (
    AstrometryConfig,
    Detection,
    ImageMetadata,
    Verification,
    WCSResult,
    solve_field,
)
from astroeasy.dotnet import docker as dotnet_docker
from astroeasy.dotnet import local as dotnet_local
from astroeasy.dotnet import runner as dotnet_runner

from .conftest import requires_indices, requires_local_install

SIZE = 1024
HERE, NOWHERE, ELSEWHERE = (
    123.0,
    200.0,
    250.0,
)  # map centres (RA) the stand-in solver treats differently


def map_header(ra: float = HERE, dec: float = 10.0, crpix=(512.5, 512.5)) -> fits.Header:
    m = WCS(naxis=2)
    m.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    m.wcs.crval = [ra, dec]
    m.wcs.crpix = list(crpix)
    m.wcs.cd = [[-1.0e-4, 0.0], [0.0, 1.0e-4]]
    header = m.to_header()
    header["IMAGEW"], header["IMAGEH"] = SIZE, SIZE
    return header


def write_map(path: Path, **kwargs) -> None:
    fits.PrimaryHDU(header=map_header(**kwargs)).writeto(path, overwrite=True)


def write_solution(directory: Path, base: str, star_list: bytes | None, **kwargs) -> None:
    write_map(directory / f"{base}.wcs", **kwargs)
    (directory / f"{base}.match").write_bytes(b"match")
    (directory / f"{base}.solved").write_bytes(b"\x01")
    if star_list is not None:
        (directory / f"{base}.rdls").write_bytes(star_list)


# -- the contract, with a stand-in for solve-field ------------------------------------------------


class Solver:
    """Stands in for one run directory's solve-field. The solve writes a first-pass solution; the verify
    step writes ``verify_finds`` ("same": a re-tweaked copy of the map, "elsewhere": another solution,
    None: nothing) and exits with ``verify_exit``. Records what the verify step could see."""

    def __init__(
        self, directory: Path, verify_finds="same", verify_exit=0, solve_ok=True, base="sources"
    ):
        self.dir, self.finds, self.exit, self.solve_ok, self.base = (
            directory,
            verify_finds,
            verify_exit,
            solve_ok,
            base,
        )
        self.calls: list[tuple] = []
        self.visible: set[str] = set()

    def __call__(self, solve, verify) -> bool:
        self.calls.append((solve, verify))
        if solve:
            if self.solve_ok:
                write_solution(self.dir, self.base, b"solve stars")
            return self.solve_ok
        self.visible = {p.name for p in self.dir.iterdir()}
        if self.finds == "same":
            write_solution(self.dir, self.base, b"deep-index stars", crpix=(512.9, 512.3))
        elif self.finds == "elsewhere":
            write_solution(self.dir, self.base, b"deep-index stars", ra=ELSEWHERE)
        return self.exit == 0


def solve_then_verify(solver: Solver, solve="solve", verify="verify"):
    return dotnet_runner._solve_then_verify(solver, solve, verify, solver.dir, solver.base)


def crval1(path: Path) -> float:
    return fits.getheader(path)["CRVAL1"]


class TestAfterAFreshSolve:
    def test_the_verify_step_sees_the_map_it_is_given_and_no_earlier_result(self, tmp_path):
        solver = Solver(tmp_path)
        solve_then_verify(solver)
        assert dotnet_runner.PRIOR_WCS in solver.visible
        assert not solver.visible & {
            "sources.wcs",
            "sources.match",
            "sources.solved",
            "sources.rdls",
        }

    def test_the_verify_step_is_given_the_first_pass_map(self, tmp_path):
        solver = Solver(tmp_path)
        solve_then_verify(solver)
        assert crval1(tmp_path / dotnet_runner.PRIOR_WCS) == HERE

    def test_a_solution_that_agrees_is_verified_and_the_solves_star_list_kept(self, tmp_path):
        assert solve_then_verify(Solver(tmp_path)) is Verification.VERIFIED
        assert fits.getheader(tmp_path / "sources.wcs")["CRPIX1"] == pytest.approx(
            512.9
        )  # the re-tweaked map
        assert (tmp_path / "sources.rdls").read_bytes() == b"solve stars"

    def test_a_solution_elsewhere_is_a_replacement_with_its_own_star_list(self, tmp_path):
        assert (
            solve_then_verify(Solver(tmp_path, verify_finds="elsewhere")) is Verification.REPLACED
        )
        assert crval1(tmp_path / "sources.wcs") == ELSEWHERE
        # the first pass's stars belong to another field: they do not go with this map
        assert (tmp_path / "sources.rdls").read_bytes() == b"deep-index stars"

    def test_a_verify_step_that_finds_nothing_returns_the_first_pass_unverified(self, tmp_path):
        solver = Solver(tmp_path, verify_finds=None)
        assert solve_then_verify(solver) is Verification.UNVERIFIED
        assert crval1(tmp_path / "sources.wcs") == HERE
        assert (tmp_path / "sources.match").exists()
        assert (tmp_path / "sources.rdls").read_bytes() == b"solve stars"

    def test_a_verify_step_that_fails_fails_the_solve(self, tmp_path):
        assert solve_then_verify(Solver(tmp_path, verify_exit=255)) is None

    def test_a_failed_solve_is_not_verified(self, tmp_path):
        solver = Solver(tmp_path, solve_ok=False)
        assert solve_then_verify(solver) is None
        assert solver.calls == [("solve", None)]

    def test_with_the_verify_step_off_the_first_pass_is_returned(self, tmp_path):
        solver = Solver(tmp_path)
        assert solve_then_verify(solver, verify=None) is Verification.NOT_RUN
        assert solver.calls == [("solve", None)]
        assert crval1(tmp_path / "sources.wcs") == HERE


class TestASuppliedMap:
    """The caller wrote ``sources.wcs``; there is no solve."""

    @pytest.fixture
    def supplied(self, tmp_path):
        write_map(tmp_path / "sources.wcs")
        return tmp_path

    def test_a_solution_that_agrees_is_verified(self, supplied):
        solver = Solver(supplied)
        assert solve_then_verify(solver, solve=None) is Verification.VERIFIED
        assert solver.calls == [(None, "verify")]

    def test_a_solution_elsewhere_is_a_replacement(self, supplied):
        assert (
            solve_then_verify(Solver(supplied, verify_finds="elsewhere"), solve=None)
            is Verification.REPLACED
        )

    def test_the_star_list_is_the_verify_steps_own(self, supplied):
        """With no solve there is no solve's list to keep."""
        solve_then_verify(Solver(supplied), solve=None)
        assert (supplied / "sources.rdls").read_bytes() == b"deep-index stars"

    def test_nothing_found_is_a_failure_even_when_the_step_exits_zero(self, supplied):
        assert solve_then_verify(Solver(supplied, verify_finds=None), solve=None) is None
        assert not (
            supplied / "sources.wcs"
        ).exists()  # nothing a reader could mistake for a result

    def test_a_verify_step_that_fails_fails(self, supplied):
        assert solve_then_verify(Solver(supplied, verify_exit=1), solve=None) is None


class TestAgreement:
    """Agreement means the same field: judged over the inner half of the field, where a re-tweak moves
    a map least, to a tolerance scaled to the frame."""

    def test_a_re_tweak_agrees(self, tmp_path):
        write_map(tmp_path / "a.wcs")
        write_map(tmp_path / "b.wcs", crpix=(514.0, 511.0))
        assert dotnet_runner._same_solution(tmp_path / "a.wcs", tmp_path / "b.wcs")

    def test_a_re_tweak_of_several_pixels_agrees(self, tmp_path):
        """On a real 2048 px frame the verify step confirmed the first pass against a deeper index (56
        matched stars against 33, the same sky tile) and its re-tweak moved one inner-half point 6.1 px."""
        write_map(tmp_path / "a.wcs")
        write_map(tmp_path / "b.wcs", crpix=(512.5 + 6.1, 512.5))
        assert dotnet_runner._same_solution(tmp_path / "a.wcs", tmp_path / "b.wcs")

    def test_a_map_moved_by_more_than_the_tolerance_does_not(self, tmp_path):
        tolerance = dotnet_runner.AGREEMENT_FRACTION * SIZE
        write_map(tmp_path / "a.wcs")
        write_map(tmp_path / "b.wcs", crpix=(512.5 + tolerance + 1.0, 512.5))
        assert not dotnet_runner._same_solution(tmp_path / "a.wcs", tmp_path / "b.wcs")

    def test_another_field_does_not(self, tmp_path):
        write_map(tmp_path / "a.wcs")
        write_map(tmp_path / "b.wcs", ra=HERE + 0.2)  # about two frames of this map away
        assert not dotnet_runner._same_solution(tmp_path / "a.wcs", tmp_path / "b.wcs")


# -- the backends ---------------------------------------------------------------------------------


class TestBothBackendsRunTheVerifyStepForASuppliedMap:
    """The local backend used to stop before the verify step: it looked for the .match a solve leaves,
    and a supplied map has none. Verify-only now means: run the step, report whether it ran."""

    def test_local(self, tmp_path):
        write_map(tmp_path / dotnet_runner.PRIOR_WCS)
        assert dotnet_local.run_against_local(None, tmp_path, "touch ran") is True
        assert (tmp_path / "ran").exists()

    def test_local_reports_a_step_that_failed(self, tmp_path):
        write_map(tmp_path / dotnet_runner.PRIOR_WCS)
        assert dotnet_local.run_against_local(None, tmp_path, "false") is False

    @pytest.mark.parametrize("returncode, expected", [(0, True), (255, False)])
    def test_docker(self, monkeypatch, tmp_path, returncode, expected):
        ran = []

        def fake_run(cmd, **kwargs):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, returncode, "", "")

        monkeypatch.setattr(dotnet_docker.subprocess, "run", fake_run)
        write_map(tmp_path / dotnet_runner.PRIOR_WCS)
        verify = f"solve-field --verify {dotnet_runner.PRIOR_WCS} sources.fits"
        assert (
            dotnet_docker.run_against_container(None, tmp_path, tmp_path, "img", verify) is expected
        )
        assert len(ran) == 1 and "--verify" in ran[0]


class StandInSolveField:
    """What solve-field leaves behind, keyed on map centres: a solve finds ``solve_finds``; a verify step
    re-finds a map at HERE (re-tweaked), finds HERE for a map at ELSEWHERE, and finds nothing for a map at
    NOWHERE. It always exits 0, as the real solver does when it finds nothing."""

    def __init__(self):
        self.solve_finds = HERE

    def __call__(self, words: list[str], directory: Path) -> subprocess.CompletedProcess:
        if "--verify" not in words:
            write_solution(directory, "sources", None, ra=self.solve_finds)
        else:
            given = crval1(directory / words[words.index("--verify") + 1])
            if given == HERE:
                write_solution(directory, "sources", None, crpix=(512.9, 512.3))
            elif given == ELSEWHERE:
                write_solution(directory, "sources", None)
        return subprocess.CompletedProcess(words, 0, "", "")


@pytest.fixture
def solve_field_stand_in(monkeypatch):
    """The same stand-in solve-field behind both backends. They share the subprocess module, so one
    replacement serves both: a docker command names the run directory in its bind mount."""
    stand_in = StandInSolveField()

    def run(cmd, cwd=None, **kwargs):
        if cmd[0] != "docker":
            return stand_in(list(cmd), Path(cwd))
        mount = next(
            w for w in cmd if w.startswith("--mount=") and w.endswith("target=/home/starman")
        )
        return stand_in(list(cmd), Path(mount.split("source=", 1)[1].split(",", 1)[0]))

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(dotnet_runner, "ensure_pinned_solver", lambda docker_image: None)
    return stand_in


@pytest.fixture
def detections() -> list[Detection]:
    rng = np.random.default_rng(0)
    return [
        Detection(x=float(x), y=float(y), flux=float(f))
        for x, y, f in rng.uniform(1, SIZE - 1, (30, 3))
    ]


BACKENDS = pytest.mark.parametrize(
    "docker_image", [None, "astrometry-cli"], ids=["local", "docker"]
)


@BACKENDS
@pytest.mark.parametrize(
    "given, success, verification",
    [
        (HERE, True, Verification.VERIFIED),
        (ELSEWHERE, True, Verification.REPLACED),
        (NOWHERE, False, None),  # a bad map with no replacement fails, though the verifier exits 0
    ],
    ids=["good map", "replaced map", "bad map"],
)
def test_a_supplied_map_gives_the_same_answer_on_both_backends(
    solve_field_stand_in, detections, tmp_path, docker_image, given, success, verification
):
    config = AstrometryConfig(indices_path=tmp_path, docker_image=docker_image)
    existing = WCSResult.from_fits_header(map_header(ra=given))
    result = solve_field(
        detections, ImageMetadata(width=SIZE, height=SIZE), config, existing_wcs=existing
    )
    assert (result.success, result.verification) == (success, verification)
    assert (result.wcs is None) is not success


@BACKENDS
@pytest.mark.parametrize(
    "solve_finds, verification",
    [
        (HERE, Verification.VERIFIED),
        (ELSEWHERE, Verification.REPLACED),
        (NOWHERE, Verification.UNVERIFIED),
    ],
    ids=["confirmed", "replaced", "nothing confirmed"],
)
def test_a_fresh_solve_reports_what_its_verify_step_found(
    solve_field_stand_in, detections, tmp_path, docker_image, solve_finds, verification
):
    solve_field_stand_in.solve_finds = solve_finds
    config = AstrometryConfig(indices_path=tmp_path, docker_image=docker_image)
    result = solve_field(detections, ImageMetadata(width=SIZE, height=SIZE), config)
    assert result.success is True
    assert result.verification is verification
    if verification is Verification.UNVERIFIED:
        assert result.wcs.center_ra == pytest.approx(NOWHERE)  # the first pass, as it was


@BACKENDS
def test_a_fresh_solve_with_the_verify_step_off_says_so(
    solve_field_stand_in, detections, tmp_path, docker_image
):
    config = AstrometryConfig(
        indices_path=tmp_path, docker_image=docker_image, verify_solution=False
    )
    result = solve_field(detections, ImageMetadata(width=SIZE, height=SIZE), config)
    assert (result.success, result.verification) == (True, Verification.NOT_RUN)


# -- the real solver ------------------------------------------------------------------------------

# astrometry.net's own test index (solver/index-9918.fits in its source tree). Set this to run the
# negative control below; the release check runs it against the pinned solver.
NEGATIVE_CONTROL_INDEX = os.environ.get("ASTROEASY_NEGATIVE_CONTROL_INDEX")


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


@requires_local_install
@pytest.mark.skipif(
    not (NEGATIVE_CONTROL_INDEX and Path(NEGATIVE_CONTROL_INDEX).is_file()),
    reason="set ASTROEASY_NEGATIVE_CONTROL_INDEX to astrometry.net's solver/index-9918.fits",
)
@pytest.mark.parametrize(
    "docker_image", [None, "astrometry-cli"], ids=["local", "docker transport"]
)
def test_real_solver_a_map_it_cannot_confirm_is_not_verified(
    docker_over_local_solver, tmp_path, docker_image
):
    """The negative control from the 1.3.0 review: three sources, a map nothing confirms, and a solver that
    finds zero solutions and exits 0. Through 1.3.0 the Docker backend returned the map unchanged as a
    success, and the local one never ran the verify step."""
    indices = tmp_path / "indices"
    indices.mkdir()
    shutil.copy(NEGATIVE_CONTROL_INDEX, indices / "index-9918.fits")
    m = WCS(naxis=2)
    m.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    m.wcs.crval = [123.0, 0.0]
    m.wcs.crpix = [32.0, 32.0]
    m.wcs.cd = [[-0.001, 0.0], [0.0, 0.001]]
    header = m.to_header()
    header["IMAGEW"], header["IMAGEH"] = 64, 64
    sources = [
        Detection(x=10.0, y=10.0, flux=3.0),
        Detection(x=16.0, y=30.0, flux=2.0),
        Detection(x=45.0, y=13.0, flux=1.0),
    ]
    config = AstrometryConfig(
        indices_path=indices,
        docker_image=docker_image,
        cpulimit_seconds=3,
        tweak_order=0,
        min_sources_for_attempt=3,
    )
    ran = []
    real_run = subprocess.run

    def spy(cmd, **kwargs):
        ran.append(list(cmd))
        return real_run(cmd, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess, "run", spy)
        result = solve_field(
            sources,
            ImageMetadata(width=64, height=64),
            config,
            existing_wcs=WCSResult.from_fits_header(header),
        )
    assert any("--verify" in c for c in ran)  # the verify step ran, on both backends
    assert result.success is False
    assert result.verification is None


@requires_local_install
@requires_indices
class TestRealSolverPositiveControl:
    """A map the real solver just found verifies; the same map moved a degree does not."""

    @pytest.fixture
    def solved(self, sample_detections, sample_metadata, local_config):
        first = solve_field(sample_detections, sample_metadata, local_config)
        if not first.success:
            pytest.skip("these indices do not solve the sample field")
        return first

    def test_its_own_solution_verifies(
        self, solved, sample_detections, sample_metadata, local_config
    ):
        assert solved.verification is Verification.VERIFIED
        again = solve_field(
            sample_detections, sample_metadata, local_config, existing_wcs=solved.wcs
        )
        assert (again.success, again.verification) == (True, Verification.VERIFIED)

    def test_a_moved_map_is_not_verified(
        self, solved, sample_detections, sample_metadata, local_config
    ):
        header = dict(solved.wcs.raw_header)
        header["CRVAL2"] = float(header["CRVAL2"]) + (1.0 if float(header["CRVAL2"]) < 80 else -1.0)
        moved = WCSResult.from_fits_header(header)
        again = solve_field(sample_detections, sample_metadata, local_config, existing_wcs=moved)
        assert again.verification is not Verification.VERIFIED
