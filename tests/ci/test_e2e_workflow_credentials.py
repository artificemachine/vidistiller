"""Verify the CI fixture can pass the actual registration policy."""

import re
from pathlib import Path

import yaml

from app.schemas import _validate_password_strength


ROOT = Path(__file__).resolve().parents[2]


def test_e2e_registration_and_login_use_valid_shared_fixture():
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    steps = workflow["jobs"]["e2e-tests"]["steps"]
    run_step = next(step for step in steps if step.get("name") == "Run e2e tests")
    pattern = r'process\.env\.E2E_TEST_PASSWORD\s*\|\|\s*"([^"]+)"'
    defaults = []
    for path in ("e2e/global-setup.ts", "e2e/tests/auth-flow.spec.ts"):
        match = re.search(pattern, (ROOT / path).read_text())
        assert match is not None
        defaults.append(match.group(1))

    assert defaults[0] == defaults[1]
    effective = run_step["env"].get("E2E_TEST_PASSWORD", defaults[0])
    _validate_password_strength(effective)
