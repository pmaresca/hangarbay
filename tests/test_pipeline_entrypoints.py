"""The Makefile runs pipeline steps as `python -m pipelines.<step>`; make sure each module loads that way."""

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("module", ["pipelines.fetch", "pipelines.normalize", "pipelines.publish"])
def test_pipeline_module_runs_as_script(module):
    # A fresh interpreter, like `python -m`, with a run_name other than __main__ so the step doesn't run
    code = f"import runpy; runpy.run_module({module!r}, run_name='entrypoint_check')"
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
