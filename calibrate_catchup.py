"""
calibrate_catchup.py  –  how fast do victims' expected payments catch up with the minimum wage?

IDEA (see the three-claim example)
    x = ln W - ln V          W = minimum-wage level, V = victim's expected monthly value
    x mixes the pending gap with a SIZE term (how many minimum wages the victim's
    annuities are worth). The size term jumps when a claim is added or ends, which is
    what made victim-level growth unusable before.
    -> split each victim's history into SPELLS: consecutive quarters with the same number
       of active claims (rewrites keep the number, so they do not break a spell).
       Within a spell the size term is constant, so growth of V comes only from
       indexation, court factors, status and noise.

MAIN ESTIMATE (uses growth only, no levels)
    Take quarter-to-quarter growth of V within spells, without a status change
    (103->103 and 102->102). For each calendar quarter: average growth over victims.
    Lag model: share S(k) = exp(-(k+0.5)/mu) of the wage growth from k months ago is not yet
    in payments (the AR(1) of delayed_inflation.py), so the expected growth in a quarter is
        a + beta * dC(mu),   dC = sum_j x_(m-j) * [S(j-3) - S(j)],  x = ln FORWARD
      1. LINK TEST: beta free. If its range includes 0, payments do not follow the minimum
         wage and mu cannot be calibrated.
      2. LAG: beta = 1 (full pass-through), mu = best fit on a grid of 3..120 months.
    Tested on made-up victims with known lags 6 / 18 / 36 months: estimates 4 / 15 / 33.

PICTURE OF CATCH-UP (direction only)
    Relative gap = x minus its spell average. The band table shows average growth of V
    for victims further behind / ahead of their usual level. A rising pattern means
    catch-up. Not used for mu: with spells of 2-4 years the spell average absorbs part of
    the catch-up and the pattern looks steeper than it is.

INPUTS
    annuity_data.xlsx
        sheet "index"   : VICTIM | 1 | 4 | 7 | ...  expected monthly value V (empty = victim ended)
        sheet "prob"    : VICTIM | 1 | 4 | 7 | ...  average status (103 = all claims paid)
        sheet "victims" : VICTIM | REPORT_ID        first REPORT_ID of the victim
                          (or a REPORT_ID column in the "index" sheet)
        Column t = observation (t-1) months after the victim's first REPORT_ID.
    claims_presence.xlsx (first sheet)
        VICTIM | CLAIM_ID | <REPORT_ID> | <REPORT_ID> | ...   value 1 = claim present,
        0 or empty = not present. Original claims only (no resurrected claims).
    inflation_input.xlsx (first sheet): REPORT_ID | FORWARD  (monthly minimum-wage forwards)

RESURRECTED CLAIMS
    V may contain claims resurrected by the grouping after they reached MAX_PAYMENT_DATE,
    carried forward with minimum-wage growth. Those follow the minimum wage mechanically
    and would make catch-up look faster. A victim-quarter is marked "possibly contains a
    resurrected claim" from the first quarter in which the victim's claim count FELL while
    the victim continued. The main result uses only unmarked quarters ("clean"); the result
    with all quarters is shown next to it.

OUTPUT  catchup_calibration.xlsx (summary, bands, robustness, bootstrap, spells), catchup_calibration.png
"""
import numpy as np
import pandas as pd
from scipy.stats import gamma

# ============================================================ CONFIG
ANNUITY_FILE   = "annuity_data.xlsx"
PRESENCE_FILE  = "claims_presence.xlsx"
INFLATION_FILE = "inflation_input.xlsx"
MIN_SPELL_Q    = 8                 # spells shorter than this (in quarters) are not used
ROBUST_SPELL_Q = (4, 8, 12)
AGE_BANDS      = (0, 3, 8, 99)     # years since the victim's first REPORT_ID
N_BANDS        = 5                 # gap bands (quantiles) in the band table
N_BOOT         = 200
SEED           = 1
OUT_XLSX       = "catchup_calibration.xlsx"
OUT_PNG        = "catchup_calibration.png"

PAID = 103


def rid_to_m(rid):
    rid = np.asarray(rid, dtype=np.int64)
    return (rid // 100) * 12 + (rid % 100) - 1


def m_to_rid(m):
    m = np.asarray(m, dtype=np.int64)
    return (m // 12) * 100 + (m % 12) + 1


# ============================================================ load
def load_victims():
    idx = pd.read_excel(ANNUITY_FILE, sheet_name="index")
    prob = pd.read_excel(ANNUITY_FILE, sheet_name="prob")
    if "REPORT_ID" in idx.columns:
        vic = idx[["VICTIM", "REPORT_ID"]]
    else:
        vic = pd.read_excel(ANNUITY_FILE, sheet_name="victims")[["VICTIM", "REPORT_ID"]]

    def long(df, name):
        cols = [c for c in df.columns if str(c).strip().isdigit()]
        out = df[["VICTIM"] + cols].melt(id_vars="VICTIM", var_name="timing", value_name=name)
        out["timing"] = out["timing"].astype(int)
        return out

    d = long(idx, "V").merge(long(prob, "status"), on=["VICTIM", "timing"], how="left")
    d = d.dropna(subset=["V"]).merge(vic, on="VICTIM")
    d = d[d["V"] > 0]
    d["m"] = rid_to_m(d["REPORT_ID"]) + d["timing"] - 1
    d["first_m"] = rid_to_m(d["REPORT_ID"])
    d["paid"] = np.where(d["status"] >= PAID - 1e-9, PAID, PAID - 1)
    return d[["VICTIM", "m", "first_m", "V", "paid"]].sort_values(["VICTIM", "m"])


def load_presence():
    p = pd.read_excel(PRESENCE_FILE)
    cols = [c for c in p.columns if str(c).strip().isdigit()]
    long = p.melt(id_vars=["VICTIM", "CLAIM_ID"], value_vars=cols, var_name="REPORT_ID", value_name="present")
    long["m"] = rid_to_m(long["REPORT_ID"].astype(int))
    long["present"] = (pd.to_numeric(long["present"], errors="coerce").fillna(0) > 0).astype(int)
    return long.groupby(["VICTIM", "m"])["present"].sum().rename("count").reset_index()


def load_wage():
    inf = pd.read_excel(INFLATION_FILE)[["REPORT_ID", "FORWARD"]].dropna().sort_values("REPORT_ID")
    m = rid_to_m(inf["REPORT_ID"])
    if np.any(np.diff(m) != 1):
        raise ValueError("inflation file must have consecutive monthly REPORT_IDs")
    x = np.log(inf["FORWARD"].to_numpy(float))
    return pd.Series(np.cumsum(x), index=m), int(m[0]), x


# ============================================================ build spells and transitions
def build(d, cnt, lnW):
    d = d.merge(cnt, on=["VICTIM", "m"], how="left")
    # a quarter with V but no claim marked in the presence table (e.g. a quarter filled with
    # the prior value) counts as "unknown", not as zero claims, so it does not break a spell
    d["count"] = d["count"].replace(0, np.nan)
    d["count"] = d.groupby("VICTIM")["count"].ffill().bfill()
    d = d.dropna(subset=["count"])
    d["x"] = lnW.reindex(d["m"]).to_numpy() - np.log(d["V"].to_numpy())
    d = d.dropna(subset=["x"])
    g = d.groupby("VICTIM")
    prev_m, prev_c = g["m"].shift(), g["count"].shift()
    new = prev_m.isna() | (d["m"] - prev_m != 3) | (d["count"] != prev_c)
    d["spell"] = new.cumsum()
    d["spell_len"] = d.groupby("spell")["m"].transform("size")
    # possible resurrected claim: from the first quarter where the count fell (victim continues)
    fell = (~prev_m.isna()) & (d["m"] - prev_m == 3) & (d["count"] < prev_c)
    d["flag"] = fell.astype(int).groupby(d["VICTIM"]).cummax()
    # transitions within a spell
    nx = d.groupby("spell")[["V", "paid", "m", "flag"]].shift(-1)
    t = d.assign(V1=nx["V"], paid1=nx["paid"], m1=nx["m"], flag1=nx["flag"]).dropna(subset=["V1"])
    t["r"] = np.log(t["V1"] / t["V"])
    t["move"] = t["paid"].astype(int).astype(str) + "->" + t["paid1"].astype(int).astype(str)
    t["age"] = (t["m"] - t["first_m"]) / 12
    t["clean"] = (t["flag1"] == 0)
    return d, t


# ============================================================ estimation (growth within spells)
SAME = ["103->103", "102->102"]
MU_GRID = np.arange(3, 121)


def kernel_matrix(m0, x, months):
    rows = []
    j = np.arange(len(x) + 3)
    for mu in MU_GRID:
        S = lambda k: np.where(k < 0, 1.0, gamma.sf(k + 0.5, 1.0, scale=mu))
        rows.append(np.convolve(x, S(j - 3) - S(j))[: len(x)][months - m0])
    return np.vstack(rows)


def fit(g, w, D):
    """(A) beta = 1: SSE per mu. (B) free beta: SSE and beta per mu."""
    sseA, sseB, beta = [], [], []
    sw = np.sqrt(w)
    for d_ in D:
        a = np.average(g - d_, weights=w)
        sseA.append((w * (g - a - d_) ** 2).sum())
        X = np.c_[np.ones_like(d_), d_] * sw[:, None]
        bb = np.linalg.lstsq(X, g * sw, rcond=None)[0]
        sseB.append((w * (g - bb[0] - bb[1] * d_) ** 2).sum()); beta.append(bb[1])
    return np.array(sseA), np.array(sseB), np.array(beta)


def series(t, m0, x):
    s = t[t["move"].isin(SAME)]
    g = s.groupby("m1")["r"].agg(["mean", "size"])
    mm = g.index.to_numpy().astype(int)
    keep = (mm - m0 >= 0) & (mm - m0 < len(x))
    return mm[keep], g["mean"].to_numpy()[keep], g["size"].to_numpy(float)[keep]


def estimate(t, m0, x):
    mm, g, w = series(t, m0, x)
    if len(mm) < 12:
        return dict(n=int(w.sum()), quarters=len(mm), mu=np.nan, beta=np.nan, edge=True)
    D = kernel_matrix(m0, x, mm)
    sA, sB, beta = fit(g, w, D)
    i, k = int(np.argmin(sA)), int(np.argmin(sB))
    return dict(n=int(w.sum()), quarters=len(mm), mu=float(MU_GRID[i]), edge=i in (0, len(MU_GRID) - 1),
                beta=float(beta[k]), mu_free=float(MU_GRID[k]), sseA=sA, sseB=sB, betas=beta,
                months=mm, g=g, w=w, D=D)


def bootstrap(t, m0, x, est, rng):
    s = t[t["move"].isin(SAME)]
    mm = est["months"]
    s = s[s["m1"].isin(mm)]
    vic = pd.Index(s["VICTIM"].unique())
    r_, c_ = vic.get_indexer(s["VICTIM"]), np.searchsorted(mm, s["m1"].to_numpy())
    N = np.zeros((len(vic), len(mm))); R = np.zeros_like(N)
    np.add.at(N, (r_, c_), 1.0); np.add.at(R, (r_, c_), s["r"].to_numpy())
    out = []
    for _ in range(N_BOOT):
        wv = np.bincount(rng.integers(0, len(vic), len(vic)), minlength=len(vic)).astype(float)
        n_, s_ = wv @ N, wv @ R
        k = n_ > 0
        sA, sB, beta = fit(s_[k] / n_[k], n_[k], est["D"][:, k])
        out.append((MU_GRID[int(np.argmin(sA))], beta[int(np.argmin(sB))]))
    return np.array(out)


# ============================================================ main
def main():
    rng = np.random.default_rng(SEED)
    d = load_victims()
    cnt = load_presence()
    lnW, m0, x = load_wage()
    d, t = build(d, cnt, lnW)

    use = t[(t["spell_len"] >= MIN_SPELL_Q) & t["clean"]].copy()
    est = estimate(use, m0, x)
    boot = bootstrap(use, m0, x, est, rng) if N_BOOT else np.empty((0, 2))
    est_all = estimate(t[t["spell_len"] >= MIN_SPELL_Q], m0, x)
    # placebo: wage growth shifted 12 months into the future
    xp = np.r_[x[12:], np.zeros(12)]
    Dp = kernel_matrix(m0, xp, est["months"])
    sAp, _, _ = fit(est["g"], est["w"], Dp)
    placebo_worse = bool(sAp.min() > est["sseA"].min())

    # picture of catch-up: relative-gap bands
    use["gap"] = use["x"] - use.groupby("spell")["x"].transform("mean")
    use["r_rel"] = use["r"] - use.groupby("spell")["r"].transform("mean")
    use["band"] = pd.qcut(use["gap"], N_BANDS, labels=[f"Q{i+1}" for i in range(N_BANDS)])
    bands = []
    for mv in SAME:
        sb = use[use["move"] == mv]
        for b_, grp in sb.groupby("band", observed=True):
            bands.append((mv, b_, grp["gap"].mean(), grp["r"].mean(), grp["r_rel"].mean(), len(grp)))
    bands = pd.DataFrame(bands, columns=["move", "gap band", "average relative gap",
                                         "average quarterly growth of V", "growth vs spell average",
                                         "transitions"])
    status = (t[t["spell_len"] >= MIN_SPELL_Q].groupby("move")["r"].agg(["mean", "size"])
              .rename(columns={"mean": "average log growth", "size": "transitions"}).reset_index())

    # robustness
    rob = []
    for L in ROBUST_SPELL_Q:
        for lab, sub in (("clean", t[(t["spell_len"] >= L) & t["clean"]]),
                         ("all quarters", t[t["spell_len"] >= L])):
            e = estimate(sub, m0, x); rob.append((f"min spell {L} quarters", lab, e["n"], e["mu"], e["edge"], e["beta"]))
    for lo, hi in zip(AGE_BANDS[:-1], AGE_BANDS[1:]):
        e = estimate(use[(use["age"] >= lo) & (use["age"] < hi)], m0, x)
        rob.append((f"age {lo}-{hi} years", "clean", e["n"], e["mu"], e["edge"], e["beta"]))
    e = estimate(use[use["move"] == "103->103"], m0, x)
    rob.append(("only 103->103", "clean", e["n"], e["mu"], e["edge"], e["beta"]))
    rob = pd.DataFrame(rob, columns=["variant", "quarters used", "transitions", "mu (months)",
                                     "mu at grid edge", "beta (link test)"])

    sp = d.drop_duplicates("spell")
    pct = lambda v, f: " / ".join(f.format(q) for q in np.nanpercentile(v, [5, 50, 95])) if len(v) else ""
    link = bool(len(boot) and np.percentile(boot[:, 1], 5) > 0.2)
    summary = pd.DataFrame({"item": [
        "victims", "spells (all)", f"spells with at least {MIN_SPELL_Q} quarters",
        "transitions used (same status, clean, long spells)", "calendar quarters used",
        "STEP 1 link test: beta (share of wage growth reaching payments)",
        "STEP 1 beta bootstrap 5% / 50% / 95%",
        "STEP 1 placebo (future wage) fits worse",
        "STEP 2 mu: mean lag in months (full pass-through)",
        "STEP 2 mu bootstrap 5% / 50% / 95%",
        "STEP 2 mu at grid edge",
        "mu using all quarters (incl. possibly resurrected claims)",
        "RESULT link shown (beta 5% quantile > 0.2)",
        "RESULT mu usable (link shown, not at grid edge, placebo worse)"],
        "value": [
        d["VICTIM"].nunique(), int(sp.shape[0]), int((sp["spell_len"] >= MIN_SPELL_Q).sum()),
        est["n"], est["quarters"],
        est["beta"], pct(boot[:, 1], "{:.2f}"), placebo_worse,
        est["mu"], pct(boot[:, 0], "{:.0f}"), est["edge"],
        est_all["mu"],
        link, bool(link and not est["edge"] and placebo_worse)]})
    by_mu = pd.DataFrame({"mu_months": MU_GRID, "SSE_full_passthrough": est["sseA"],
                          "SSE_free_beta": est["sseB"], "beta": est["betas"], "SSE_placebo": sAp})
    spells = sp[["VICTIM", "spell", "m", "count", "spell_len", "flag"]].rename(
        columns={"spell_len": "quarters", "flag": "possibly_resurrected"})
    spells.insert(2, "start_REPORT_ID", m_to_rid(spells.pop("m")))

    with pd.ExcelWriter(OUT_XLSX) as xw:
        summary.to_excel(xw, sheet_name="summary", index=False)
        by_mu.to_excel(xw, sheet_name="by_mu", index=False)
        rob.to_excel(xw, sheet_name="robustness", index=False)
        bands.to_excel(xw, sheet_name="catch-up bands", index=False)
        status.to_excel(xw, sheet_name="status moves", index=False)
        if len(boot):
            pd.DataFrame(boot, columns=["mu", "beta"]).to_excel(xw, sheet_name="bootstrap", index=False)
        spells.to_excel(xw, sheet_name="spells", index=False)

    try:
        import matplotlib; matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(1, 3, figsize=(17, 4.5))
        ax[0].plot(MU_GRID, est["sseA"] / est["sseA"].min(), label="full pass-through")
        ax[0].plot(MU_GRID, sAp / est["sseA"].min(), ls="--", label="placebo (future wage)")
        ax[0].set_xlabel("mean lag mu (months)"); ax[0].set_ylabel("error / minimum")
        ax[0].set_title("Error curve: a clear dip = mu identified"); ax[0].legend()
        ax[1].plot(MU_GRID, est["betas"]); ax[1].axhline(1, c="grey", lw=.8); ax[1].axhline(0, c="grey", lw=.8)
        ax[1].set_xlabel("mean lag mu (months)"); ax[1].set_title("beta: share of wage growth reaching payments")
        for mv, c in zip(SAME, ("C0", "C1")):
            sb = bands[bands["move"] == mv]
            ax[2].plot(100 * sb["average relative gap"], 100 * sb["growth vs spell average"], "o-", c=c, label=mv)
        ax[2].axhline(0, c="grey", lw=.8); ax[2].axvline(0, c="grey", lw=.8)
        ax[2].set_xlabel("relative gap at start of quarter, %"); ax[2].set_ylabel("growth vs spell average, %")
        ax[2].set_title("Catch-up picture (direction only)"); ax[2].legend()
        fig.tight_layout(); fig.savefig(OUT_PNG, dpi=120)
    except Exception as e:
        print("plot skipped:", e)

    pd.set_option("display.max_colwidth", 70); pd.set_option("display.width", 160)
    print(summary.to_string(index=False)); print(); print(rob.to_string(index=False))


if __name__ == "__main__":
    main()
