"""Each process loads only part of the code, unlike the tests, which import everything."""

import subprocess
import sys

import pytest

CHECK_MODELS = "import {module}; from expense_intake.db import Base; Base.metadata.sorted_tables"


@pytest.mark.parametrize("module", ["public_api", "internal_api", "worker", "cli"])
def test_models_are_complete_in_every_process(module):
    code = CHECK_MODELS.format(module=f"expense_intake.{module}")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
