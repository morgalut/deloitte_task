from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from airport_intel.domain.contracts import AnalysisScope, MetricValue
from airport_intel.domain.metrics import count, growth, ratio


def test_scope_rejects_reversed_period_and_unknown_service():
    ok = dict(airport_ids=[1], start=date(2025, 1, 1), end_exclusive=date(2026, 1, 1), snapshot_id=uuid4())
    AnalysisScope(**ok)
    for bad in ({"end_exclusive": date(2025, 1, 1)}, {"service_scope": "other"}, {"airport_ids": []}):
        with pytest.raises(ValidationError):
            AnalysisScope(**{**ok, **bad})


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity"])
def test_metric_rejects_non_finite(bad):
    with pytest.raises(ValidationError):
        MetricValue(metric_id="m", value=Decimal(bad), unit="fraction", state="observed")


def test_missing_is_never_zero():
    assert ratio("m", 1, 0).value is None
    assert ratio("m", None, 5).value is None
    assert ratio("m", 0, 5).value == 0
    assert count("m", None, "flights").state == "missing"
    with pytest.raises(ValidationError):
        MetricValue(metric_id="m", value=None, unit="fraction", state="observed")


def test_growth():
    assert growth("g", 110, 100).value == Decimal("0.1")
    assert growth("g", 110, 0).value is None
    assert growth("g", None, 100).value is None
