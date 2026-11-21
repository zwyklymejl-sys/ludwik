"""
delayed_inflation.py  –  STEP 2: delayed (not yet released) minimum-wage inflation.

GOALS (from the start of the project)
    - Annuities for care follow the minimum wage, but with a delay: an increase
      reaches claims only gradually (requests, negotiation, court).
    - The current approach takes the product of the last 24 monthly forwards. When
      inflation falls it releases the high-inflation period too quickly, and a single
      large month makes it jump in and out.
    - Wanted: a prudent measure that comes down more slowly after a peak, has one
      parameter calibrated on data (no artificial credibility factors), and is stable.

MODEL
    x_t  = ln FORWARD_t (monthly minimum-wage forwards, same file as step 1)
    S(k) = share of wage growth from k months ago still NOT in payments
         = 1 - GammaCDF(k + 0.5; n, mu/n)       (n = 1: exponential lag, AR(1))
    Pending (delayed) inflation at REPORT_ID t:
         P_t = sum_k S(k) * x_(t-k)      cumulative % = exp(P_t) - 1
    - The weights add up to mu, so with steady inflation the result equals the
      mu-month product: a mu of 24 gives the same level as your 24-month window.
    - After a peak it decays more slowly than a window of the same mean length,
      because some of the delay is uncertain (some annuities are indexed late).
    - No cliff: a large month fades out gradually instead of dropping out at month 25.
    mu comes from step 1 (calibrate_lag.py); n must be the same as in step 1.

RELEASE PATH (input for the cash-flow model, month 1 = month after the as-of date)
    With no further wage growth, the pending amount reaches payments as
         R_h = P_t - sum_k S(k + h) * x_(t-k),   h = 1, 2, ...
    monthly factor_h = exp(R_h - R_(h-1)),  cumulative_h = exp(R_h) -> exp(P_t).
    Future wage growth is NOT included: that belongs to your base indexation
    assumption (Markov path / flat rate).

EXCESS OVER THE HISTORICAL AVERAGE (avoid double counting with the Markov path)
    The Markov index is estimated on history in which payments were always catching
    up with past increases, so an average amount of catch-up is already inside it.
    P_bar = average of P_t over the reference period (set it to the period of the
    data used for the Markov matrices). Excess = exp(P_t - P_bar) - 1; the excess
    release path scales R_h by (P_t - P_bar) / P_t. A negative excess means the
    current delayed inflation is below its historical average.

OUTPUT
    delayed_inflation.xlsx  (summary, history, release_path, weights)
    delayed_inflation.png
"""
import numpy as np
import pandas as pd
from scipy.stats import gamma

# ============================================================ CONFIG
INFLATION_FILE  = "inflation_input.xlsx"
INFLATION_SHEET = 0
MU              = None        # months; None = read mu_hat (group ALL) from CALIBRATION_FILE
CALIBRATION_FILE = "lag_calibration.xlsx"
SHAPE_N         = 1.0         # must equal SHAPE_N in calibrate_lag.py
WINDOW          = 24          # comparator: plain rolling product (your current method)
ASOF            = None        # REPORT_ID of the calculation; None = last month in the file
REF_FROM        = 200501      # reference period for the historical average P_bar
REF_TO          = None        # None = ASOF
RELEASE_MONTHS  = 120         # length of the release path
HISTORY_FROM    = 200501      # first REPORT_ID shown in the history table
OUT_XLSX        = "delayed_inflation.xlsx"
OUT_PNG         = "delayed_inflation.png"


def rid_to_m(rid):
    rid = np.asarray(rid, dtype=np.int64)
    return (rid // 100) * 12 + (rid % 100) - 1


def m_to_rid(m):
    m = np.asarray(m, dtype=np.int64)
    return (m // 12) * 100 + (m % 12) + 1


def survival(k, mu, n=SHAPE_N):
    return gamma.sf(np.asarray(k, dtype=float) + 0.5, n, scale=mu / n)


def main():
    mu = MU
    if mu is None:
        cal = pd.read_excel(CALIBRATION_FILE, sheet_name="summary")
        mu = float(cal.loc[cal["group"] == "ALL", "mu_hat"].iloc[0])
    inf = pd.read_excel(INFLATION_FILE, sheet_name=INFLATION_SHEET)[["REPORT_ID", "FORWARD"]]
    inf = inf.dropna().sort_values("REPORT_ID").reset_index(drop=True)
    m = rid_to_m(inf["REPORT_ID"])
    if np.any(np.diff(m) != 1):
        raise ValueError("inflation file must have consecutive monthly REPORT_IDs")
    x = np.log(inf["FORWARD"].to_numpy(float))
    T = len(x)
    asof = int(inf["REPORT_ID"].iloc[-1]) if ASOF is None else ASOF
    ta = int(rid_to_m(asof) - m[0])

    S = survival(np.arange(T + RELEASE_MONTHS + 1), mu)
    P = np.convolve(x, S[:T])[:T]                           # P_t = sum_k S(k) x_(t-k)
    Wn = np.convolve(x, np.ones(WINDOW))[:T]                # rolling window sum

    ref_to = asof if REF_TO is None else REF_TO
    ref = (inf["REPORT_ID"] >= REF_FROM) & (inf["REPORT_ID"] <= ref_to)
    P_bar = float(P[ref.to_numpy()].mean())

    # release path from the as-of date (no future wage growth)
    past = x[: ta + 1][::-1]                                 # x_(t-k), k = 0..ta
    R = np.array([P[ta] - np.sum(S[h: h + ta + 1] * past) for h in range(RELEASE_MONTHS + 1)])
    scale = (P[ta] - P_bar) / P[ta] if P[ta] != 0 else 0.0
    Rex = R * scale
    h = np.arange(1, RELEASE_MONTHS + 1)
    release = pd.DataFrame({
        "month_after_asof": h,
        "REPORT_ID": m_to_rid(rid_to_m(asof) + h),
        "monthly_factor": np.exp(np.diff(R)),
        "cumulative_released_%": np.expm1(R[1:]),
        "share_of_pending_released": R[1:] / P[ta] if P[ta] else np.nan,
        "excess_monthly_factor": np.exp(np.diff(Rex)),
        "excess_cumulative_%": np.expm1(Rex[1:]),
    })

    hist = pd.DataFrame({"REPORT_ID": inf["REPORT_ID"],
                         "pending_delayed_%": np.expm1(P),
                         f"window_{WINDOW}m_%": np.where(np.arange(T) >= WINDOW - 1, np.expm1(Wn), np.nan),
                         "excess_over_average_%": np.expm1(P - P_bar)})
    hist = hist[(hist["REPORT_ID"] >= HISTORY_FROM) & (hist["REPORT_ID"] <= asof)]

    k = np.arange(0, 121)
    weights = pd.DataFrame({"lag_months_k": k, "S(k)_model": S[:121],
                            f"window_{WINDOW}m": (k < WINDOW).astype(float)})

    summary = pd.DataFrame({
        "item": ["as-of REPORT_ID", "mean lag mu (months)", "shape n",
                 "pending delayed inflation (cumulative %)",
                 f"plain {WINDOW}-month window (cumulative %)",
                 "historical average pending P_bar (cumulative %)",
                 "reference period for P_bar",
                 "excess over historical average (cumulative %)",
                 "half of pending released after (months)",
                 "90% of pending released after (months)"],
        "value": [asof, mu, SHAPE_N, np.expm1(P[ta]), np.expm1(Wn[ta]), np.expm1(P_bar),
                  f"{REF_FROM}-{ref_to}", np.expm1(P[ta] - P_bar),
                  int(np.argmax(R[1:] >= 0.5 * P[ta]) + 1) if P[ta] > 0 else None,
                  int(np.argmax(R[1:] >= 0.9 * P[ta]) + 1) if P[ta] > 0 and R[-1] >= 0.9 * P[ta] else None]})

    with pd.ExcelWriter(OUT_XLSX) as xw:
        summary.to_excel(xw, sheet_name="summary", index=False)
        hist.to_excel(xw, sheet_name="history", index=False)
        release.to_excel(xw, sheet_name="release_path", index=False)
        weights.to_excel(xw, sheet_name="weights", index=False)

    try:
        import matplotlib; matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(1, 2, figsize=(13, 4.5))
        t = pd.to_datetime(hist["REPORT_ID"].astype(str), format="%Y%m")
        ax[0].plot(t, 100 * hist["pending_delayed_%"], label=f"delayed inflation, mu={mu:g}")
        ax[0].plot(t, 100 * hist[f"window_{WINDOW}m_%"], label=f"{WINDOW}-month window")
        ax[0].axhline(100 * np.expm1(P_bar), ls=":", c="grey", label="historical average")
        ax[0].set_ylabel("cumulative %"); ax[0].set_title("Delayed inflation by REPORT_ID"); ax[0].legend()
        ax[1].plot(h, 100 * release["cumulative_released_%"], label="pending released")
        ax[1].plot(h, 100 * release["excess_cumulative_%"], label="excess over average released")
        ax[1].set_xlabel(f"months after {asof}"); ax[1].set_ylabel("cumulative %")
        ax[1].set_title("Release path into payments (no new wage growth)"); ax[1].legend()
        fig.tight_layout(); fig.savefig(OUT_PNG, dpi=120)
    except Exception as e:
        print("plot skipped:", e)

    print(summary.to_string(index=False))


if __name__ == "__main__":
    main()
