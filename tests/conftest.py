import sys

import pytest


@pytest.fixture(autouse=True)
def reset_rate_limits():
    """Rate limit counters live in process memory: start every test with empty windows."""
    module = sys.modules.get("app.core.rate_limit")
    if module is not None:
        module.reset()
    yield
