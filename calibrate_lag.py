"""
calibrate_lag.py  –  STEP 1: estimate the mean lag mu between minimum-wage growth
                     and growth of expected annuity payments.

QUESTION ANSWERED
    "How long, on average, does it take before a minimum-wage increase shows up in
     the expected payments of victims already in the portfolio?"
    That average delay (mu, in months) replaces the assumed 24-month window.

DATA USED
    1. annuity_data.xlsx (same file as the Markov code)
         sheet "prob"  : VICTIM | 1 | 4 | 7 | ...   status 102 / 103 per quarter since notification
         sheet "index" : VICTIM | 1 | 4 | 7 | ...   expected payment (court-adjusted)
       plus the notification REPORT_ID of every victim, either as a column "REPORT_ID"
       in the "index" sheet, or in a separate sheet "victims" (VICTIM | REPORT_ID).
       Column t is the observation (t-1) months after the notification REPORT_ID.
    2. inflation_input.xlsx : REPORT_ID | FORWARD   (monthly minimum-wage forwards)

METHOD (one parameter mu + a drift estimated from the data)
    a) Every pair of consecutive observations of a victim (t -> t+3) is one transition.
       Its calendar end month = notification REPORT_ID + (t+3-1) months.
       All victims and both statuses are used; nothing is filtered out.
    b) For each calendar end month m:  g_m = ln( sum next payment / sum payment )
       over all transitions ending in m (same ratio of sums as the Markov index,
       but by calendar month instead of pooled over history).
    c) Lag model: of the minimum-wage growth that happened k months ago, a share
       1 - S(k) has reached payments, S(k) = 1 - GammaCDF(k + 0.5; n, mu/n).
       n = 1 is the exponential lag (AR(1)); the same S(k) is used in step 2.
       Predicted 3-month growth: g_m = 3 * drift + dC_m(mu),
       dC_m(mu) = sum_j x_(m-j) * [S(j-3) - S(j)],  x = ln FORWARD.
       The drift absorbs growth from other causes (new annuities, court changes,
       status changes) as long as their timing is not tied to minimum-wage increases.
    d) mu = the value on a grid that minimises the weighted squared error
       (weights = sum of payments in the month).

CHECKS PRODUCED
    - Error curve over mu: a clear minimum means the data identifies mu; a flat
      curve means it does not.
    - Share of variation explained beyond the drift-only model.
    - Placebo: the same fit using minimum-wage growth shifted 12 months into the
      FUTURE. Future increases cannot cause past payments, so the placebo must fit worse.
    - Bootstrap over victims: 90% interval for mu.
    - The same fit for transitions starting in 103 and in 102 (cross-check).

OUTPUT
    lag_calibration.xlsx  (summary, error curve, monthly series, bootstrap)
    lag_calibration.png   (error curve + observed vs fitted)
"""
import numpy as np
import pandas as pd
from scipy.stats import gamma

# ============================================================ CONFIG
ANNUITY_FILE   = "annuity_data.xlsx"
STATUS_SHEET   = "prob"
PAYMENT_SHEET  = "index"
VICTIMS_SHEET  = "victims"          # used only if "REPORT_ID" is not a column of PAYMENT_SHEET
INFLATION_FILE = "inflation_input.xlsx"
INFLATION_SHEET = 0

MU_GRID   = np.arange(3, 121)       # months
SHAPE_N   = 1.0                     # 1 = exponential lag (AR(1)); keep equal to step 2
FIT_START = 200501                  # first calendar end month used in the fit
FIT_END   = None                    # None = last available
MIN_PAYMENT_SUM = 0.0               # months with smaller payment sum are ignored
N_BOOT    = 200                     # bootstrap resamples (0 = skip)
PLACEBO_SHIFT = 12                  # months
SEED      = 1
OUT_XLSX  = "lag_calibration.xlsx"
OUT_PNG   = "lag_calibration.png"


# ============================================================ helpers
def rid_to_m(rid):
    rid = np.asarray(rid, dtype=np.int64)
    return (rid // 100) * 12 + (rid % 100) - 1


def m_to_rid(m):
    m = np.asarray(m, dtype=np.int64)
    return (m // 12) * 100 + (m % 12) + 1


def survival(k, mu, n=SHAPE_N):
    """S(k): share of wage growth from k months ago NOT yet in payments; S(k<0) = 1."""
    k = np.asarray(k, dtype=float)
    s = gamma.sf(k + 0.5, n, scale=mu / n)
    return np.where(k < 0, 1.0, s)


# ============================================================ load
def load_panel():
    status = pd.read_excel(ANNUITY_FILE, sheet_name=STATUS_SHEET)
    pay = pd.read_excel(ANNUITY_FILE, sheet_name=PAYMENT_SHEET)

    if "REPORT_ID" in pay.columns:
        victims = pay[["VICTIM", "REPORT_ID"]].copy()
        pay = pay.drop(columns="REPORT_ID")
    else:
        victims = pd.read_excel(ANNUITY_FILE, sheet_name=VICTIMS_SHEET)[["VICTIM", "REPORT_ID"]]
    status = status.drop(columns=[c for c in status.columns if c == "REPORT_ID"])

    s_long = status.melt(id_vars="VICTIM", var_name="timing", value_name="status")
    p_long = pay.melt(id_vars="VICTIM", var_name="timing", value_name="payment")
    s_long["timing"] = s_long["timing"].astype(int)
    p_long["timing"] = p_long["timing"].astype(int)
    df = p_long.merge(s_long, on=["VICTIM", "timing"], how="left")
    df = df.sort_values(["VICTIM", "timing"])

    # fill interior gaps with the prior value (as in your data preparation),
    # but do not extend a victim beyond its last observation
    last = df.dropna(subset=["payment"]).groupby("VICTIM")["timing"].max().rename("last_t")
    df = df.merge(last, on="VICTIM", how="inner")
    df = df[df["timing"] <= df["last_t"]].drop(columns="last_t")
    df[["payment", "status"]] = df.groupby("VICTIM")[["payment", "status"]].ffill()
    df = df.dropna(subset=["payment"])

    df = df.merge(victims, on="VICTIM", how="inner")
    df["cal_m"] = rid_to_m(df["REPORT_ID"]) + df["timing"] - 1
    df["state"] = np.where(df["status"] == 103, 103, 102)
    return df


def build_transitions(df):
    g = df.groupby("VICTIM")
    df = df.assign(next_payment=g["payment"].shift(-1),
                   next_timing=g["timing"].shift(-1),
                   next_cal_m=g["cal_m"].shift(-1))
    tr = df.dropna(subset=["next_payment"])
    tr = tr[tr["next_timing"] - tr["timing"] == 3].copy()
    tr["end_m"] = tr["next_cal_m"].astype(int)
    return tr[["VICTIM", "state", "end_m", "payment", "next_payment"]]


def load_inflation():
    inf = pd.read_excel(INFLATION_FILE, sheet_name=INFLATION_SHEET)
    inf = inf[["REPORT_ID", "FORWARD"]].dropna().sort_values("REPORT_ID")
    m = rid_to_m(inf["REPORT_ID"])
    if np.any(np.diff(m) != 1):
        raise ValueError("inflation file must have consecutive monthly REPORT_IDs")
    return int(m[0]), np.log(inf["FORWARD"].to_numpy(float))


# ============================================================ model
def delta_C(x, m0, end_months, mu, shift=0):
    """Predicted 3-month log growth from the wage (without drift) for each end month."""
    K = len(x) + 3
    j = np.arange(K)
    w = survival(j - 3, mu) - survival(j, mu)            # kernel S(j-3) - S(j)
    xs = np.zeros_like(x)
    if shift > 0:                                         # placebo: use future wage growth
        xs[:-shift] = x[shift:]
    else:
        xs = x
    conv = np.convolve(xs, w)[: len(x)]                   # conv[t] = sum_j w_j x_(t-j)
    idx = end_months - m0
    out = np.full(len(end_months), np.nan)
    ok = (idx >= 0) & (idx < len(x))
    out[ok] = conv[idx[ok]]
    return out


def fit(g, wt, D):
    """Weighted LS with a drift for every mu (rows of D). Returns sse, drift."""
    r = g[None, :] - D
    W = wt.sum()
    drift = (r * wt).sum(1) / W
    sse = ((r - drift[:, None]) ** 2 * wt).sum(1)
    return sse, drift


def monthly_series(tr, end_months):
    agg = tr.groupby("end_m").agg(num=("next_payment", "sum"), den=("payment", "sum"),
                                  n=("payment", "size"))
    agg = agg.reindex(end_months)
    return agg


def run_group(tr, x, m0, label, months_fit, D):
    agg = monthly_series(tr, months_fit)
    ok = (agg["den"] > MIN_PAYMENT_SUM) & (agg["num"] > 0)
    g = np.log(agg["num"][ok] / agg["den"][ok]).to_numpy()
    wt = agg["den"][ok].to_numpy()
    Dk = D[:, ok.to_numpy()]
    sse, drift = fit(g, wt, Dk)
    i = int(np.argmin(sse))
    sse0 = ((g - np.average(g, weights=wt)) ** 2 * wt).sum()
    res = dict(group=label, months_used=int(ok.sum()), transitions=int(agg["n"][ok].sum()),
               mu_hat=float(MU_GRID[i]), drift_per_year=float(np.expm1(12 * drift[i] / 3)),
               sse_min=float(sse[i]), sse_drift_only=float(sse0),
               explained_beyond_drift=float(1 - sse[i] / sse0) if sse0 > 0 else np.nan,
               at_grid_edge=bool(i in (0, len(MU_GRID) - 1)))
    series = pd.DataFrame({"end_REPORT_ID": m_to_rid(months_fit[ok.to_numpy()]),
                           "observed_3m_growth": np.expm1(g),
                           "fitted_3m_growth": np.expm1(drift[i] + Dk[i]),
                           "payment_sum": wt, "transitions": agg["n"][ok].to_numpy()})
    return res, sse, series, (g, wt, ok.to_numpy())


def main():
    rng = np.random.default_rng(SEED)
    df = load_panel()
    tr = build_transitions(df)
    m0, x = load_inflation()

    lo = rid_to_m(FIT_START)
    hi = min(tr["end_m"].max(), m0 + len(x) - 1) if FIT_END is None else rid_to_m(FIT_END)
    months_fit = np.arange(lo, hi + 1)
    tr = tr[(tr["end_m"] >= lo) & (tr["end_m"] <= hi)]

    D = np.vstack([delta_C(x, m0, months_fit, mu) for mu in MU_GRID])
    Dp = np.vstack([delta_C(x, m0, months_fit, mu, shift=PLACEBO_SHIFT) for mu in MU_GRID])

    results, curves, series_all = [], {}, None
    for label, sub in (("ALL", tr), ("start 103", tr[tr["state"] == 103]),
                       ("start 102", tr[tr["state"] == 102])):
        if len(sub) == 0:
            continue
        res, sse, series, (g, wt, ok) = run_group(sub, x, m0, label, months_fit, D)
        sse_p, _ = fit(g, wt, Dp[:, ok])
        res["placebo_sse_min"] = float(sse_p.min())
        res["placebo_worse"] = bool(sse_p.min() > res["sse_min"])
        results.append(res)
        curves[label] = sse
        if label == "ALL":
            series_all = series

    # bootstrap over victims (ALL)
    boot = []
    if N_BOOT > 0:
        vic = tr["VICTIM"].unique()
        vi = pd.Index(vic)
        col = (tr["end_m"] - lo).to_numpy()
        row = vi.get_indexer(tr["VICTIM"])
        num = np.zeros((len(vic), len(months_fit))); den = np.zeros_like(num)
        np.add.at(num, (row, col), tr["next_payment"].to_numpy())
        np.add.at(den, (row, col), tr["payment"].to_numpy())
        for _ in range(N_BOOT):
            pick = rng.integers(0, len(vic), len(vic))
            N, Dn = num[pick].sum(0), den[pick].sum(0)
            ok = (Dn > MIN_PAYMENT_SUM) & (N > 0)
            sse, _ = fit(np.log(N[ok] / Dn[ok]), Dn[ok], D[:, ok])
            boot.append(MU_GRID[int(np.argmin(sse))])
        boot = np.array(boot)
        results[0]["boot_p05"] = float(np.percentile(boot, 5))
        results[0]["boot_median"] = float(np.median(boot))
        results[0]["boot_p95"] = float(np.percentile(boot, 95))

    summary = pd.DataFrame(results)
    profile = pd.DataFrame({"mu_months": MU_GRID, **{f"SSE {k}": v for k, v in curves.items()}})
    with pd.ExcelWriter(OUT_XLSX) as xw:
        summary.to_excel(xw, sheet_name="summary", index=False)
        profile.to_excel(xw, sheet_name="error_curve", index=False)
        series_all.to_excel(xw, sheet_name="monthly_series_ALL", index=False)
        if len(boot):
            pd.DataFrame({"mu_boot": boot}).to_excel(xw, sheet_name="bootstrap", index=False)
        pd.DataFrame({"setting": ["SHAPE_N", "FIT_START", "FIT_END", "INFLATION_FILE"],
                      "value": [SHAPE_N, FIT_START, m_to_rid(hi), INFLATION_FILE]}
                     ).to_excel(xw, sheet_name="settings", index=False)

    try:
        import matplotlib; matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(1, 2, figsize=(13, 4.5))
        for k, v in curves.items():
            ax[0].plot(MU_GRID, v / v.min(), label=k)
        ax[0].set_xlabel("mean lag mu (months)"); ax[0].set_ylabel("error / minimum error")
        ax[0].set_title("Error curve: a clear minimum = mu identified"); ax[0].legend()
        t = pd.to_datetime(series_all["end_REPORT_ID"].astype(str), format="%Y%m")
        sm = lambda v: 100 * pd.Series(v).rolling(12, min_periods=6).mean()
        ax[1].plot(t, sm(series_all["observed_3m_growth"]), lw=1.2, label="observed (12-month average)")
        ax[1].plot(t, sm(series_all["fitted_3m_growth"]), lw=1.2, label=f"fitted, mu={results[0]['mu_hat']:.0f}")
        ax[1].set_ylabel("3-month payment growth, %")
        ax[1].set_title("Payment growth: observed vs fitted (ALL)"); ax[1].legend()
        fig.tight_layout(); fig.savefig(OUT_PNG, dpi=120)
    except Exception as e:                      # plotting is optional
        print("plot skipped:", e)

    pd.set_option("display.width", 200)
    print(summary.T.to_string())


if __name__ == "__main__":
    main()
