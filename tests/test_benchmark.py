import argparse

import pytest

import benchmarks.run_benchmark as benchmark
from benchmarks.run_benchmark import positive_int


@pytest.mark.parametrize("value", ["0", "-1", "not-a-number"])
def test_positive_int_rejects_invalid_benchmark_arguments(value):
    with pytest.raises(argparse.ArgumentTypeError):
        positive_int(value)


def test_positive_int_accepts_positive_benchmark_argument():
    assert positive_int("3") == 3


def test_peak_memory_is_optional_without_posix_resource(monkeypatch):
    """Windows has no ``resource`` module; reporting must not crash there."""
    monkeypatch.setattr(benchmark, "resource", None)
    assert benchmark.peak_memory_mb() is None
