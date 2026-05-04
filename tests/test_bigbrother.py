import inspect
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.bigbrother import BigBrotherAgent


def test_bigbrother_init_signature_no_llm_macro_enabled():
    sig = inspect.signature(BigBrotherAgent.__init__)
    assert "llm_macro_enabled" not in sig.parameters
