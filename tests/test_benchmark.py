import argparse

import pytest

from benchmarks.run_benchmark import positive_int


@pytest.mark.parametrize("value", ["0", "-1", "not-a-number"])
def test_positive_int_rejects_invalid_benchmark_arguments(value):
    with pytest.raises(argparse.ArgumentTypeError):
        positive_int(value)


def test_positive_int_accepts_positive_benchmark_argument():
    assert positive_int("3") == 3
