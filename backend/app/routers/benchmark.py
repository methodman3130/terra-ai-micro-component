"""Benchmark endpoints.

Scores are read back exactly as the harness wrote them: by commodity,
geography, frequency and horizon, never pooled across units or frequencies.

The ``interpretation`` block is part of the response on purpose. A MASE below 1
compares against the declared training scaling quantity; it does not by itself
demonstrate superiority over both out-of-sample naive forecasts. The API states
that next to the number rather than leaving a reader to infer a win.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app import db
from app.forecasting.harness import DECLARED_BOX, seasonal_naive_is_independent

router = APIRouter(prefix="/benchmark", tags=["benchmark"])

BASELINE_MODELS = ("RandomWalk", "SeasonalNaive")


def _beats_all_baselines(series_id: str, found: list[dict]) -> dict:
    """Candidates that beat every baseline at their own horizon, on paired MAE.

    Baselines must be matched twice over, and both matchings are load-bearing.

    Horizon: comparing a candidate at h=1 against a baseline at h=3 would judge
    it against a longer, harder task and manufacture false wins.

    Origin set: methods have different minimum training lengths, so they are not
    scored at the same origins. AutoARIMA needs 96 usable observations where the
    others need 60, and therefore scores 93 to 96 origins per series against
    their 127 to 132. Differencing aggregate MAE across unequal origin sets is
    not a comparison of the methods; it is partly a comparison of the periods
    they happened to be scored on. Earlier versions of this function did exactly
    that and understated AutoARIMA on 12 of 26 series-horizon cells.

    The comparison is therefore recomputed from the retained per-origin records
    on the target dates the two methods share.
    """
    sql = """
        SELECT c.model, c.horizon, b.model AS base_model,
               count(*) AS n_common,
               avg(abs(c.error)) AS mae_candidate,
               avg(abs(b.error)) AS mae_base
        FROM benchmark_origin c
        JOIN benchmark_origin b
          ON  b.protocol_id   = c.protocol_id
          AND b.series_id     = c.series_id
          AND b.horizon       = c.horizon
          AND b.target_period = c.target_period
        WHERE c.series_id = :sid
          AND b.model IN ('RandomWalk', 'SeasonalNaive')
          AND c.model <> b.model
        GROUP BY c.model, c.horizon, b.model
    """
    try:
        pairs = db.rows(sql, sid=series_id)
    except Exception:
        return {"winners": [], "detail": [],
                "note": "per-origin records unavailable; paired comparison not computed"}

    by_cand: dict[tuple, list[dict]] = {}
    for r in pairs:
        by_cand.setdefault((r["model"], r["horizon"]), []).append(r)

    winners, detail = [], []
    for (model, horizon), rows in sorted(by_cand.items()):
        if model in BASELINE_MODELS:
            continue
        beats = all(r["mae_candidate"] < r["mae_base"] for r in rows)
        got_both = {r["base_model"] for r in rows} >= set(BASELINE_MODELS)
        entry = {
            "model": model,
            "horizon": horizon,
            "beats_all": bool(beats and got_both),
            "against": {
                r["base_model"]: {
                    "n_common": r["n_common"],
                    "skill": (None if not r["mae_base"]
                              else 1 - r["mae_candidate"] / r["mae_base"]),
                } for r in rows
            },
        }
        detail.append(entry)
        if entry["beats_all"]:
            winners.append(f"{model}@h{horizon}")
    return {"winners": winners, "detail": detail,
            "note": "Paired on common target dates. Methods with different minimum "
                    "training lengths are scored at different origins, so aggregate "
                    "MAE is not comparable across them."}


@router.get("/protocol")
def protocol() -> dict:
    """The declared parameter box and what it means."""
    return {
        "declared_box": DECLARED_BOX.as_dict(),
        "mandatory_comparators": ["RandomWalk", "SeasonalNaive (only where m > 1)"],
        "candidates": ["AutoETS", "AutoARIMA"],
        "notes": [
            "AutoARIMA runs inside the declared box, not on library defaults. "
            "Leaving defaults on would void the preregistration.",
            "On an annual series m = 1, so seasonal naive duplicates the random walk "
            "and is not reported as an independent second baseline.",
            "Targets are original observations only. Imputed values are never scored.",
        ],
    }


@router.get("/{series_id}")
def scores(series_id: str, horizon: int | None = Query(None)) -> dict:
    sql = """
        SELECT b.model, b.horizon, b.n_origins, b.mase, b.mae, b.rmse, b.bias,
               b.engine, b.scored_at, p.label AS protocol, p.declared_box,
               s.frequency, s.unit, s.commodity, s.geography_name
        FROM benchmark_score b
        JOIN benchmark_protocol p ON p.protocol_id = b.protocol_id
        JOIN series s ON s.series_id = b.series_id
        WHERE b.series_id = :sid
    """
    params: dict = {"sid": series_id}
    if horizon is not None:
        sql += " AND b.horizon = :h"
        params["h"] = horizon
    sql += " ORDER BY b.horizon, b.model, b.engine"

    try:
        found = db.rows(sql, **params)
    except Exception as exc:
        raise HTTPException(503, f"database unavailable: {exc}") from exc
    if not found:
        raise HTTPException(404, f"no scores recorded for series {series_id!r}")

    frequency = found[0]["frequency"]
    season_length = {"monthly": 12, "quarterly": 4}.get(frequency, 1)

    beats_all = _beats_all_baselines(series_id, found)

    # Disagreement between engines scoring the same model is reportable.
    by_key: dict[tuple, set] = {}
    for r in found:
        by_key.setdefault((r["model"], r["horizon"]), set()).add(r["engine"])
    cross_checked = [f"{m}@h{h}" for (m, h), engines in by_key.items() if len(engines) > 1]

    return {
        "series_id": series_id,
        "frequency": frequency,
        "scores": found,
        "interpretation": {
            "mase_caveat": (
                "MASE below 1 compares errors against the declared training scaling "
                "quantity. It does not by itself demonstrate superiority over both "
                "out-of-sample naive forecasts; paired comparator errors remain necessary."
            ),
            "beats_all_baselines_on_mae": beats_all["winners"],
            "paired_comparison": beats_all,
            "seasonal_naive_independent": seasonal_naive_is_independent(season_length),
            "cross_checked_models": cross_checked,
            "bias_sign": "e = forecast - actual; positive mean error indicates overforecasting.",
            "pooling": "Scores are not pooled across commodity, unit, frequency or horizon.",
        },
    }
