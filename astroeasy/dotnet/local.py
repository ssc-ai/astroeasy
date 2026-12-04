import logging
import os
import shutil
import subprocess
from pathlib import Path

from astroeasy.dotnet import solver_version

logger = logging.getLogger(__name__)

# astrometry.net's solve-field shells out to the system python for helper
# scripts (e.g. astrometry.util.removelines). Disable user site-packages so
# those scripts use the system packages they were built against, rather than
# picking up incompatible versions from ~/.local (e.g. NumPy 2.x).
_SOLVE_ENV = {**os.environ, "PYTHONNOUSERSITE": "1"}


def run_against_local(
    solve_field_command: str | None,
    run_directory: Path,
    verify_command: str | None = None,
):
    """Run solve-field locally.

    Args:
        solve_field_command: The solve-field command to run, or None to skip.
        run_directory: Directory containing input files and for output.
        verify_command: Optional verification command to run after solving.

    Returns:
        With a solve: True if it left a .match file and the verify step, if any, ran. With only a verify
        step: True if the step ran. solve-field exits 0 whether or not the step confirmed anything, so the
        caller judges that from the files the step wrote (``runner._solve_then_verify``).
    """
    logger.debug(f"[run_against_local] run_directory: {run_directory}")

    if solve_field_command is None and verify_command:
        # Verifying a map the caller set up: there is no solve, so no .match to wait for.
        return _run_verify(verify_command, run_directory)

    # Run the first solve-field command
    if solve_field_command:
        logger.debug(f"[run_against_local] command: {solve_field_command}")
        result = subprocess.run(
            solve_field_command.split(),
            capture_output=True,
            text=True,
            cwd=run_directory,
            env=_SOLVE_ENV,
        )

        # Log stdout/stderr for debugging
        if result.stdout:
            for line in result.stdout.strip().split("\n")[-10:]:  # Last 10 lines
                logger.debug(f"[solve-field stdout] {line}")
        if result.stderr:
            for line in result.stderr.strip().split("\n")[-10:]:  # Last 10 lines
                logger.debug(f"[solve-field stderr] {line}")

        if result.returncode != 0:
            logger.warning(f"[run_against_local] solve-field returned {result.returncode}")

    # Check for .match file (sources.match or image.match)
    match_files = list(run_directory.glob("*.match"))
    successful_fit = len(match_files) > 0

    logger.info(f"[run_against_local] successful_fit: {successful_fit}")

    if not successful_fit:
        # Log what files were created for debugging
        files = list(run_directory.iterdir())
        logger.debug(f"[run_against_local] files in run_directory: {[f.name for f in files]}")

    if verify_command and successful_fit:
        return _run_verify(verify_command, run_directory)

    return successful_fit


def _run_verify(verify_command: str, run_directory: Path) -> bool:
    """Run the verify step; True if it ran (exit 0)."""
    result = subprocess.run(
        verify_command.split(),
        capture_output=True,
        text=True,
        cwd=run_directory,
        env=_SOLVE_ENV,
    )
    if result.returncode != 0:
        # Keeping the first-pass WCS here would make the answer depend on whether this host's
        # verify step can run, so a solve whose verify failed is not a solve.
        logger.error(
            f"[run_against_local] verification step failed (solve-field returned "
            f"{result.returncode}); discarding this solution"
        )
        for line in f"{result.stdout}\n{result.stderr}".strip().split("\n")[-10:]:
            logger.error(f"[solve-field verify] {line}")
        return False
    logger.info("[run_against_local] verification step complete")
    return True


def test_dotnet_install() -> bool:
    """Test that solve-field is on the PATH and is the astrometry.net release astroeasy is pinned to.

    Returns:
        True if it is (or another release is accepted via ASTROEASY_ALLOW_UNPINNED_SOLVER).
    """
    solve_field_path = shutil.which("solve-field")
    if solve_field_path is None:
        logger.error("solve-field (Astrometry.net) is not installed or not in PATH")
        return False
    logger.info(f"solve-field found at: {solve_field_path}")
    return solver_version.solver_is_acceptable(solver_version.read_solver_revision(None))

if __name__ == "__main__":
    test_dotnet_install()
