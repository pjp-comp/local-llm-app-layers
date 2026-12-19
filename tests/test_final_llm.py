"""The final app end to end through its HTTP API (slow: real models). Run with: pytest -m llm"""
import pytest

pytestmark = pytest.mark.llm


def test_final_app_smoke():
    from final import smoke_test
    assert smoke_test.main() == 0
