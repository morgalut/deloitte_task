"""MEDIAN candidate (design section 7.2): pointwise median of member forecasts that are fully valid.

A member counts only if it fitted and returned `horizon` finite, non-negative points for the expected months; at
least two valid members are required at both fit and predict time, otherwise the ensemble is rejected. The ensemble
is a candidate to be evaluated like any other, never assumed better than its members.
"""
from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from airport_intel.application.forecasting.types import (
    MAX_HORIZON,
    Fitted,
    Forecaster,
    ForecastPoint,
    ModelRejected,
    Series,
)

MIN_MEMBERS = 2


@dataclass(frozen=True)
class _Member:
    model: Forecaster
    fitted: Fitted


class MedianEnsemble:
    id = "MEDIAN"

    def __init__(self, members: Sequence[Forecaster]):
        if len(members) < MIN_MEMBERS:
            raise ValueError(f"MEDIAN needs at least {MIN_MEMBERS} member forecasters")
        ids = [m.id for m in members]
        if len(set(ids)) != len(ids):
            raise ValueError(f"duplicate member ids: {ids}")
        self.members = tuple(members)
        # Eligible as soon as two members can fit.
        self.min_history = sorted(m.min_history for m in members)[MIN_MEMBERS - 1]

    def fit(self, train: Series) -> Fitted:
        fitted: list[_Member] = []
        notes: list[str] = []
        for m in self.members:
            try:
                f = m.fit(train)
            except ModelRejected as exc:
                notes.append(f"member {m.id} rejected at fit: {exc.reason}")
                continue
            fitted.append(_Member(m, f))
            notes.extend(f"member {m.id}: {w}" for w in f.warnings)
        if len(fitted) < MIN_MEMBERS:
            raise ModelRejected(self.id, f"only {len(fitted)} member(s) fitted; need {MIN_MEMBERS}")
        train_end = fitted[0].fitted.train_end
        if any(mf.fitted.train_end != train_end for mf in fitted):
            raise ModelRejected(self.id, "members disagree on train_end")
        return Fitted(model_id=self.id, train_end=train_end, state=tuple(fitted), warnings=notes)

    def predict(self, fitted: Fitted, horizon: int) -> list[ForecastPoint]:
        if not isinstance(horizon, int) or horizon < 1 or horizon > MAX_HORIZON:
            raise ValueError(f"horizon must be an integer in 1..{MAX_HORIZON}, got {horizon!r}")
        valid: list[list[ForecastPoint]] = []
        expected = None
        for mf in fitted.state:
            try:
                pts = mf.model.predict(mf.fitted, horizon)
            except ModelRejected as exc:
                fitted.warnings.append(f"member {mf.model.id} rejected at predict: {exc.reason}")
                continue
            months = [p.month for p in pts]
            ok = len(pts) == horizon and all(math.isfinite(p.value) and p.value >= 0 for p in pts)
            if ok and expected is not None and months != expected:
                ok = False
            if not ok:
                fitted.warnings.append(f"member {mf.model.id} returned invalid points; excluded")
                continue
            expected = months
            valid.append(pts)
        if len(valid) < MIN_MEMBERS or expected is None:
            raise ModelRejected(self.id, f"only {len(valid)} member(s) produced valid points; need {MIN_MEMBERS}")
        return [
            ForecastPoint(month=month, value=float(statistics.median(pts[i].value for pts in valid)))
            for i, month in enumerate(expected)
        ]
