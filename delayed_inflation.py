"""
delayed_inflation.py  –  delayed (not yet released) minimum-wage inflation.

Model
    x_t  = ln FORWARD_t                       monthly minimum-wage forwards
    S(k) = 1 - GammaCDF(k + 0.5; n, MU/n)     share of the increase from k months ago
                                               not yet in annuity payments
    P_t  = sum over all past months k of S(k) * x_(t-k)
    delayed inflation at REPORT_ID t = exp(P_t) - 1

    All available history is used; the weights S(k) add up to MU.
    SHAPE_N = 1 is the exponential lag, equivalent to the AR(1) P_t = lam*P_(t-1) + sqrt(lam)*x_t,
    lam = exp(-1/MU).

Input   inflation_input.xlsx, first sheet, columns REPORT_ID and FORWARD (consecutive months)
Output  delayed_inflation.xlsx, sheet "history":
        REPORT_ID | delayed_inflation_% | window_24m_%   (the plain 24-month product, for comparison only)
        The first years are a burn-in: the lag reaches further back than the data.
"""
import numpy as np
import pandas as pd
from scipy.stats import gamma

INFLATION_FILE = "inflation_input.xlsx"
MU             = 24       # mean lag in months
SHAPE_N        = 1.0      # 1 = exponential lag (AR(1))
WINDOW         = 24       # comparison only: plain rolling product of the last WINDOW months
OUT_XLSX       = "delayed_inflation.xlsx"


def main():
    inf = pd.read_excel(INFLATION_FILE)[["REPORT_ID", "FORWARD"]].dropna()
    inf = inf.sort_values("REPORT_ID").reset_index(drop=True)
    month = (inf["REPORT_ID"] // 100) * 12 + inf["REPORT_ID"] % 100
    if (month.diff().dropna() != 1).any():
        raise ValueError("REPORT_IDs must be consecutive months")

    x = np.log(inf["FORWARD"].to_numpy(float))
    T = len(x)
    S = gamma.sf(np.arange(T) + 0.5, SHAPE_N, scale=MU / SHAPE_N)

    delayed = np.convolve(x, S)[:T]                   # P_t = sum_k S(k) * x_(t-k)
    window = np.convolve(x, np.ones(WINDOW))[:T]      # sum of the last WINDOW months

    hist = pd.DataFrame({
        "REPORT_ID": inf["REPORT_ID"],
        "delayed_inflation_%": np.expm1(delayed),
        f"window_{WINDOW}m_%": np.where(np.arange(T) >= WINDOW - 1, np.expm1(window), np.nan),
    })
    hist.to_excel(OUT_XLSX, sheet_name="history", index=False)
    print(hist.tail(1).to_string(index=False))


if __name__ == "__main__":
    main()
