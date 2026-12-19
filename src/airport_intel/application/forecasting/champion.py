"""Champion selection from a backtest (design section 7.4).

1. Eligible: the model was evaluated without rejection on at least `min_fold_share` of all folds and of the scored
   full-window folds (scored = all actuals present and at least one model evaluated).
2. Eligible models are compared on the SAME full windows (origins where every eligible model was evaluated), so no
   WAPE from a different period is compared head-to-head.
3. Lowest pooled full-window WAPE wins, except that a simpler model (order SN < SD < RCSN < STL_ETS, unknown ids
   last) within `wape_tolerance_pp` percentage points is preferred when its |bias| is no more than
   `bias_tolerance_pp` points worse than the best model's.
4. Without comparable full windows, the seasonal-naive baseline is used if it produced a forecast at the latest
   origin; otherwise there is no forecast.

All candidates' metrics are kept in the decision, chosen or not, together with a plain-English reason.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from . import metrics
from .backtest import BacktestResult, FoldResult

Status = Literal["selected", "baseline_fallback", "no_forecast"]


@dataclass(frozen=True)
class ChampionPolicy:
    min_fold_share: float = 0.8
    wape_tolerance_pp: float = 0.5
    bias_tolerance_pp: float = 2.0
    simplicity_order: tuple[str, ...] = ("SN", "SD", "RCSN", "STL_ETS")
    baseline_id: str = "SN"


@dataclass(frozen=True)
class CandidateScore:
    model_id: str
    eligible: bool
    ineligible_reason: str | None
    folds_total: int
    folds_evaluated: int
    one_step_wape: float | None  # over the model's own evaluated folds
    full_wape: float | None  # pooled over the common full windows (None when not compared)
    full_bias: float | None
    full_mae: float | None
    full_mase: float | None
    common_windows: int


@dataclass(frozen=True)
class ChampionDecision:
    champion_id: str | None
    status: Status
    reason: str
    candidates: tuple[CandidateScore, ...]
    common_origins: tuple[date, ...] = field(default_factory=tuple)
    policy: ChampionPolicy = field(default_factory=ChampionPolicy)


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.2f}%"


def _rank(model_id: str, policy: ChampionPolicy) -> tuple[int, str]:
    order = policy.simplicity_order
    return (order.index(model_id) if model_id in order else len(order), model_id)


def _pooled(folds: list[FoldResult]) -> tuple[float | None, float | None, float | None, float | None]:
    ys = [a for f in folds for a in f.actuals]
    ps = [p for f in folds for p in f.predictions]
    mases = [f.mase for f in folds if f.mase is not None]
    if not ys:
        return None, None, None, None
    return (metrics.wape(ys, ps), metrics.bias(ys, ps), metrics.mae(ys, ps),
            statistics.fmean(mases) if mases else None)


def choose_champion(result: BacktestResult, policy: ChampionPolicy | None = None) -> ChampionDecision:
    policy = policy or ChampionPolicy()
    model_ids = list(result.summaries)
    scored = {f.origin for f in result.folds if f.evaluated and f.complete}
    eligibility: dict[str, str | None] = {}
    for mid in model_ids:
        s = result.summaries[mid]
        folds = result.folds_for(mid)
        ok_scored = sum(1 for f in folds if f.evaluated and f.origin in scored)
        if s.folds_total == 0:
            eligibility[mid] = "no folds"
        elif s.folds_evaluated / s.folds_total < policy.min_fold_share:
            eligibility[mid] = f"evaluated on {s.folds_evaluated} of {s.folds_total} folds"
        elif scored and ok_scored / len(scored) < policy.min_fold_share:
            eligibility[mid] = f"evaluated on {ok_scored} of {len(scored)} full windows"
        elif not scored:
            eligibility[mid] = "no full validation windows"
        else:
            eligibility[mid] = None
    eligible = [mid for mid in model_ids if eligibility[mid] is None]
    common = sorted(
        o for o in scored
        if all(any(f.origin == o and f.evaluated for f in result.folds_for(mid)) for mid in eligible)
    ) if eligible else []

    scores: dict[str, CandidateScore] = {}
    for mid in model_ids:
        s = result.summaries[mid]
        in_common = [f for f in result.folds_for(mid) if f.evaluated and f.origin in common]
        wape, bias_, mae, mase = _pooled(in_common) if eligibility[mid] is None else (None, None, None, None)
        scores[mid] = CandidateScore(
            model_id=mid, eligible=eligibility[mid] is None, ineligible_reason=eligibility[mid],
            folds_total=s.folds_total, folds_evaluated=s.folds_evaluated, one_step_wape=s.one_step_wape,
            full_wape=wape, full_bias=bias_, full_mae=mae, full_mase=mase,
            common_windows=len(in_common) if eligibility[mid] is None else 0,
        )
    candidates = tuple(scores[mid] for mid in model_ids)
    comparable = [scores[mid] for mid in eligible if scores[mid].full_wape is not None]

    if not comparable:
        return _fallback(result, policy, candidates, tuple(common),
                         "no model has comparable full 12-month validation windows" if not eligible or not common
                         else "WAPE is undefined on the validation windows (actuals sum to zero)")

    best = min(comparable, key=lambda c: (c.full_wape, _rank(c.model_id, policy)))
    assert best.full_wape is not None
    tol, bias_tol = policy.wape_tolerance_pp / 100, policy.bias_tolerance_pp / 100
    best_abs_bias = abs(best.full_bias) if best.full_bias is not None else None
    chosen = best
    for c in sorted(comparable, key=lambda c: _rank(c.model_id, policy)):
        if _rank(c.model_id, policy) >= _rank(best.model_id, policy):
            break
        assert c.full_wape is not None
        if c.full_wape - best.full_wape > tol:
            continue
        if c.full_bias is None or best_abs_bias is None or abs(c.full_bias) > best_abs_bias + bias_tol:
            continue
        chosen = c
        break

    n = len(common)
    if chosen is best:
        reason = (f"{best.model_id} chosen: lowest 12-step pooled WAPE {_pct(best.full_wape)} "
                  f"(bias {_pct(best.full_bias)}) over {n} common full validation window(s).")
    else:
        reason = (f"{chosen.model_id} chosen as the simpler model: WAPE {_pct(chosen.full_wape)} is within "
                  f"{policy.wape_tolerance_pp} pp of the best, {best.model_id} at {_pct(best.full_wape)}, and its bias "
                  f"{_pct(chosen.full_bias)} is not materially worse than {_pct(best.full_bias)} "
                  f"(tolerance {policy.bias_tolerance_pp} pp); {n} common full validation window(s).")
    baseline = scores.get(policy.baseline_id)
    if chosen.model_id == policy.baseline_id:
        reason += " The seasonal-naive baseline won; no other model beat it by enough to justify extra complexity."
    elif baseline is not None and baseline.full_wape is not None:
        reason += f" Baseline {policy.baseline_id} WAPE on the same windows: {_pct(baseline.full_wape)}."
    elif baseline is not None:
        reason += f" Baseline {policy.baseline_id} was not comparable: {baseline.ineligible_reason}."
    excluded = [c for c in candidates if not c.eligible]
    if excluded:
        reason += " Not eligible: " + "; ".join(f"{c.model_id} ({c.ineligible_reason})" for c in excluded) + "."
    return ChampionDecision(chosen.model_id, "selected", reason, candidates, tuple(common), policy)


def _fallback(result: BacktestResult, policy: ChampionPolicy, candidates: tuple[CandidateScore, ...],
              common: tuple[date, ...], why: str) -> ChampionDecision:
    base = policy.baseline_id
    base_folds = result.folds_for(base)
    if base_folds and result.origins:
        latest = max(base_folds, key=lambda f: f.origin)
        if latest.evaluated:
            return ChampionDecision(
                base, "baseline_fallback",
                f"{why}; using the seasonal-naive baseline {base}, which produced a valid forecast at the latest "
                f"origin {latest.origin:%Y-%m}. Its accuracy is not validated on full windows.",
                candidates, common, policy,
            )
        return ChampionDecision(None, "no_forecast",
                                f"{why}; baseline {base} was rejected at the latest origin ({latest.rejection}), "
                                "so no forecast is published.", candidates, common, policy)
    return ChampionDecision(None, "no_forecast", f"{why}; baseline {base} was not evaluated, so no forecast is "
                            "published.", candidates, common, policy)
