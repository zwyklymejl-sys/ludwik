"""
run_history.py - repeat the Markov indexation pipeline for every REPORT_ID (cutoff), newest to oldest

For every cutoff:
    1. keep only rows with REPORT_ID <= cutoff
    2. build annuity_data   (sheets prob, index, victims; gaps filled after trimming)
    3. build response       (Markov probabilities and indexes, from all history or the last WINDOW_QUARTERS)
    4. build index paths    (corrected engine, quarterly increments for 102 and 103)

INPUT   VICTIM | REPORT_ID | STATUS | EX | timing      (STATUS decimals are cut off: 102.90 -> 102)
OUTPUT  folder "runs" (all history) or e.g. "runs_last_12q" (WINDOW_QUARTERS = 12), only for the setting that was run:
        <cutoff>_annuity_data.xlsx, <cutoff>_response.xlsx
        all_indexations.xlsx or all_indexations_last_12q.xlsx, pivot table input:
        REPORT_ID (cutoff) | STATE (starting state) | HORIZON (quarter) | INDEX (quarterly increment)
"""
from pathlib import Path

import numpy as np
import pandas as pd

# ============================================================ CONFIG
SOURCE_FILE     = "victim_table.xlsx"   # .xlsx or .csv
CUTOFFS         = None                  # None = every REPORT_ID in the table, or a list, e.g. [202412, 202312]
WINDOW_QUARTERS = None                  # None = all history; 12 = only movements in the 3 years before the cutoff
HORIZON         = 404                   # quarters in the index path

STATES = [102, 103]
SUFFIX = "" if WINDOW_QUARTERS is None else f"_last_{WINDOW_QUARTERS}q"
OUT_DIR = Path(f"runs{SUFFIX}")


def month_no(report_id):
    return report_id // 100 * 12 + report_id % 100


# ============================================================ steps 1-2: annuity_data
def build_annuity_data(source, cutoff):
    df = source[source["REPORT_ID"] <= cutoff]
    timings = range(1, df["timing"].max() + 1, 3)

    def wide(column):
        w = df.pivot(index="VICTIM", columns="timing", values=column).reindex(columns=timings)
        seen_later = w.bfill(axis=1).notna()                     # observed at this timing or later?
        return w.ffill(axis=1).where(seen_later).reset_index()   # yes: prior value, no: empty

    victims = df.groupby("VICTIM", as_index=False)["REPORT_ID"].min()
    return {"prob": wide("STATUS"), "index": wide("EX"), "victims": victims}


# ============================================================ step 3: response
def markov_response(annuity, cutoff):
    prob_long = annuity["prob"].melt(id_vars="VICTIM", var_name="timing", value_name="status")
    index_long = annuity["index"].melt(id_vars="VICTIM", var_name="timing", value_name="payment")
    df = prob_long.merge(index_long, on=["VICTIM", "timing"])
    df["timing"] = df["timing"].astype(int)
    df = df.sort_values(["VICTIM", "timing"]).dropna(subset=["status", "payment"])   # remove ended annuities

    df["state"] = np.where(df["status"] == 103, 103, 102)
    df["next_state_raw"] = df.groupby("VICTIM")["status"].shift(-1)
    df["next_payment"] = df.groupby("VICTIM")["payment"].shift(-1)
    df = df.dropna(subset=["next_state_raw", "next_payment"])
    df["next_state"] = np.where(df["next_state_raw"] == 103, 103, 102)

    if WINDOW_QUARTERS is not None:
        # month in which the movement ends = first REPORT_ID of the victim + timing of the next quarter
        first = df["VICTIM"].map(annuity["victims"].set_index("VICTIM")["REPORT_ID"])
        end_month = month_no(first) + df["timing"] - 1 + 3
        df = df[end_month > month_no(cutoff) - 3 * WINDOW_QUARTERS]

    pair = ["state", "next_state"]
    prob = df.groupby(pair).size().reset_index(name="numerator")
    prob = prob.merge(df.groupby("state").size().reset_index(name="denominator"), on="state")
    prob["prob"] = prob["numerator"] / prob["denominator"]

    index = df.groupby(pair)["next_payment"].sum().reset_index(name="numerator")
    index = index.merge(df.groupby(pair)["payment"].sum().reset_index(name="denominator"), on=pair)
    index["index"] = index["numerator"] / index["denominator"]   # ratio of sums
    return {"prob": prob, "index": index}


# ============================================================ step 4: index paths
def matrices(response):
    P, I = np.zeros((2, 2)), np.ones((2, 2))
    for _, r in response["prob"].iterrows():
        P[STATES.index(r["state"]), STATES.index(r["next_state"])] = r["prob"]
    for _, r in response["index"].iterrows():
        I[STATES.index(r["state"]), STATES.index(r["next_state"])] = r["index"]
    return P, I


def index_path(P, I, start_state):
    v = np.zeros(2)
    v[STATES.index(start_state)] = 1.0
    path = []
    for _ in range(HORIZON):
        v_next = v @ (P * I)
        path.append(v_next.sum() / v.sum())
        v = v_next
    return path


# ============================================================ loop over cutoffs
def save(name, sheets):
    with pd.ExcelWriter(OUT_DIR / name) as xl:
        for sheet, table in sheets.items():
            table.to_excel(xl, sheet_name=sheet, index=False)


def main():
    read = pd.read_csv if SOURCE_FILE.lower().endswith(".csv") else pd.read_excel
    source = read(SOURCE_FILE)
    source["STATUS"] = np.floor(source["STATUS"])                # 102.90 -> 102, 103 -> 103
    OUT_DIR.mkdir(exist_ok=True)
    results = []

    for cutoff in sorted(CUTOFFS or source["REPORT_ID"].unique(), reverse=True):
        annuity = build_annuity_data(source, cutoff)
        response = markov_response(annuity, cutoff)
        P, I = matrices(response)
        if not np.allclose(P.sum(axis=1), 1):
            print(f"{cutoff}: skipped, no movements yet from 102 or from 103")
            continue

        save(f"{cutoff}_annuity_data.xlsx", annuity)
        save(f"{cutoff}_response.xlsx", response)
        for state in STATES:
            results.append(pd.DataFrame({"REPORT_ID": cutoff, "STATE": state,
                                         "HORIZON": np.arange(1, HORIZON + 1),
                                         "INDEX": index_path(P, I, state)}))
        print(f"{cutoff}: done")

    save(f"all_indexations{SUFFIX}.xlsx", {"indexations": pd.concat(results)})


if __name__ == "__main__":
    main()
