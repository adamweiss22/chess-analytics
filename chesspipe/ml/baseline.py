"""Baseline blunder-risk models, trained on the Lichess positions dataset.

Models, from simplest to strongest:
  prior            always predicts the training blunder rate
  low-clock rule   risk = 1 - clock fraction (a single hand-written heuristic)
  logistic         logistic regression on all features
  gbm-context      gradient boosting on ratings + clocks only
  gbm-no-engine    gradient boosting on ratings, clocks and board features
  gbm-full         gradient boosting on everything, incl. the engine's eval

All are evaluated on the held-out test games: ROC-AUC, PR-AUC (average
precision; the honest metric at a ~3% base rate), log loss, Brier score,
calibration error, and precision among the riskiest 5% of positions.

    python -m chesspipe.ml.baseline
Writes data/models/blunder_*.joblib, data/models/blunder_metrics.json and
docs/blunder_model.md.
"""
import argparse
import datetime as dt
import json
import time

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (average_precision_score, brier_score_loss, log_loss,
                             roc_auc_score)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .. import config
from . import features as fx
from .dataset import SILVER

MODELS = config.DATA / "models"
DOC = config.ROOT / "docs" / "blunder_model.md"
SEED = 7
GROUPS = {
    "gbm-context": fx.CONTEXT,
    "gbm-no-engine": fx.CONTEXT + fx.BOARD,
    "gbm-full": fx.FEATURES,
}


def load(split, max_rows=None):
    df = pd.read_parquet(SILVER / f"split={split}", columns=fx.FEATURES + ["is_blunder", "time_class", "game_id"])
    if max_rows and len(df) > max_rows:
        df = df.sample(max_rows, random_state=SEED)
    X = df[fx.FEATURES].astype("float32")
    return X, df["is_blunder"].to_numpy(), df


def ece(y, p, bins=10):
    """Expected calibration error over equal-count bins."""
    order = np.argsort(p)
    err = 0.0
    for chunk in np.array_split(order, bins):
        err += len(chunk) * abs(p[chunk].mean() - y[chunk].mean())
    return err / len(y)


def metrics(y, p):
    y, p = np.asarray(y, dtype=np.float64), np.asarray(p, dtype=np.float64)
    k = max(1, int(0.05 * len(p)))
    top = np.argsort(-p)[:k]
    return {
        "roc_auc": round(roc_auc_score(y, p), 4),
        "pr_auc": round(average_precision_score(y, p), 4),
        "log_loss": round(log_loss(y, np.clip(p, 1e-6, 1 - 1e-6)), 4),
        "brier": round(brier_score_loss(y, p), 5),
        "ece": round(ece(y, p), 5),
        "precision_top5pct": round(float(y[top].mean()), 4),
        "lift_top5pct": round(float(y[top].mean() / y.mean()), 2),
    }


def calibration_table(y, p, bins=10):
    order = np.argsort(p)
    return [{"predicted": round(float(p[c].mean()), 4), "observed": round(float(y[c].mean()), 4), "n": int(len(c))}
            for c in np.array_split(order, bins)]


def gbm():
    return HistGradientBoostingClassifier(
        learning_rate=0.08, max_iter=600, max_leaf_nodes=63, min_samples_leaf=200,
        l2_regularization=1.0, early_stopping=True, n_iter_no_change=25,
        scoring="loss", random_state=SEED)


def run(max_train, max_eval):
    t0 = time.time()
    Xtr, ytr, _ = load("train", max_train)
    Xva, yva, _ = load("val", max_eval)
    Xte, yte, dte = load("test")
    print(f"[baseline] train {len(Xtr):,}  val {len(Xva):,}  test {len(Xte):,} positions; "
          f"blunder rate {ytr.mean():.2%}")
    results, preds = {}, {}

    preds["prior"] = np.full(len(yte), ytr.mean())
    preds["low-clock rule"] = (1 - Xte["clock_frac"].clip(0, 1)).to_numpy()

    lr = make_pipeline(StandardScaler(), LogisticRegression(max_iter=300, C=1.0))
    lr.fit(Xtr, ytr)
    preds["logistic"] = lr.predict_proba(Xte)[:, 1]
    print(f"[baseline] logistic done ({time.time() - t0:.0f}s)")

    fitted = {}
    for name, cols in GROUPS.items():
        m = gbm()
        m.fit(Xtr[cols], ytr, X_val=Xva[cols], y_val=yva)
        preds[name] = m.predict_proba(Xte[cols])[:, 1]
        fitted[name] = m
        print(f"[baseline] {name}: {m.n_iter_} trees ({time.time() - t0:.0f}s)")

    for name, p in preds.items():
        results[name] = metrics(yte, p)

    best = fitted["gbm-full"]
    p = preds["gbm-full"]
    slices = {}
    bands = pd.cut(Xte["mover_elo"], [0, 1200, 1600, 2000, 4000], labels=["<1200", "1200-1599", "1600-1999", "2000+"])
    for key, groups in [("time_class", dte["time_class"]), ("rating", bands)]:
        for g in sorted(pd.unique(groups.astype(str))):
            mask = (groups.astype(str) == g).to_numpy()
            if mask.sum() > 5000 and yte[mask].sum() > 50:
                slices[f"{key}={g}"] = {"positions": int(mask.sum()), "blunder_rate": round(float(yte[mask].mean()), 4),
                                        **metrics(yte[mask], p[mask])}

    # positions still in the balance: the label can only fire where there is
    # winning chance left to lose, so judge the model where that is true
    contested = ((Xte["win_before"] >= 10) & (Xte["win_before"] <= 90)).to_numpy()
    slices["contested (10-90% to win)"] = {"positions": int(contested.sum()),
                                          "blunder_rate": round(float(yte[contested].mean()), 4),
                                          **metrics(yte[contested], p[contested])}
    results_contested = {name: metrics(yte[contested], q[contested]) for name, q in preds.items()
                         if name not in ("prior",)}

    sub = np.random.default_rng(SEED).choice(len(Xte), size=min(150_000, len(Xte)), replace=False)
    imp = permutation_importance(best, Xte.iloc[sub], yte[sub], scoring="average_precision",
                                 n_repeats=3, random_state=SEED, n_jobs=1)
    importance = sorted(({"feature": f, "pr_auc_drop": round(float(m), 4)}
                         for f, m in zip(fx.FEATURES, imp.importances_mean)), key=lambda r: -r["pr_auc_drop"])
    print(f"[baseline] importance done ({time.time() - t0:.0f}s)")

    MODELS.mkdir(parents=True, exist_ok=True)
    meta = {"trained_at": dt.datetime.now().isoformat(timespec="seconds"), "sklearn": sklearn.__version__,
            "features": fx.FEATURES, "label": f"win-probability drop >= {config.BLUNDER}",
            "data": "Lichess rated blitz+rapid with engine evals, 2026-11 sample",
            "n_train": len(Xtr), "n_val": len(Xva), "n_test": len(Xte), "seed": SEED}
    for name, m in fitted.items():
        joblib.dump({"model": m, "features": GROUPS[name], "meta": meta}, MODELS / f"blunder_{name}.joblib")
    report = {"meta": meta, "test": results, "test_contested": results_contested, "slices": slices, "importance": importance,
              "calibration": calibration_table(yte, p), "base_rate_test": round(float(yte.mean()), 4),
              "seconds": round(time.time() - t0)}
    (MODELS / "blunder_metrics.json").write_text(json.dumps(report, indent=2))
    write_doc(report)
    print(f"[baseline] done in {(time.time() - t0) / 60:.1f} min -> {DOC}")
    return report


def write_doc(r):
    m, t = r["meta"], dict(r["test"])
    tc = dict(r["test_contested"])
    nn_path = MODELS / "blunder_nn_metrics.json"
    nn = json.loads(nn_path.read_text()) if nn_path.exists() else {}
    for v in ("nn-board", "nn-full"):
        if v in nn:
            t[v], tc[v] = nn[v]["test"], nn[v]["test_contested"]
    if "ensemble" in nn.get("nn-full", {}):
        t["ensemble: gbm-full + nn-full"] = nn["nn-full"]["ensemble"]["test"]
        tc["ensemble: gbm-full + nn-full"] = nn["nn-full"]["ensemble"]["test_contested"]
    lines = [
        "# Blunder-risk model: baselines",
        "",
        "Predicts, before a move is played, the probability that it will be a **blunder**: a move that",
        f"costs the player {config.BLUNDER}+ points of winning probability according to Stockfish.",
        "",
        "## Data",
        "",
        f"- {m['data']}; labels from Lichess's own per-move Stockfish evaluations.",
        f"- {m['n_train']:,} training / {m['n_val']:,} validation / {m['n_test']:,} test positions,"
        " split **by game** (80/10/10 on a hash of the game id), so no game is on both sides."
        " The tree and linear models train on a random sample of that size; the neural models"
        " train on every training position (5,299,064).",
        f"- Test blunder rate: **{r['base_rate_test']:.2%}** of moves. At that imbalance ROC-AUC flatters every"
        " model, so PR-AUC and precision among the riskiest positions are the numbers to watch.",
        "- Features are computed only from what is known before the move (see `chesspipe/ml/features.py`):"
        " ratings, both clocks, the previous moves' think times, board features (legal moves,"
        " captures and checks available, material, hanging and pinned pieces, king-zone attacks), and the"
        " engine's evaluation of the current position. Think time on the move itself is excluded.",
        "",
        "## Results on held-out games",
        "",
        "| Model | ROC-AUC | PR-AUC | Precision, riskiest 5% | Lift | Log loss | Brier | ECE |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, s in t.items():
        lines.append(f"| {name} | {s['roc_auc']:.3f} | {s['pr_auc']:.3f} | {s['precision_top5pct']:.1%} | "
                     f"{s['lift_top5pct']:.1f}× | {s['log_loss']:.4f} | {s['brier']:.4f} | {s['ece']:.4f} |")
    c = r["slices"]["contested (10-90% to win)"]
    lines += ["", "`gbm-*` are histogram gradient-boosted trees (scikit-learn) with early stopping on the validation games.",
              "`gbm-no-engine` is the ablation without any Stockfish input.", ""]
    if nn:
        meta = next(iter(nn.values()))["meta"]
        lines += ["`nn-*` are a residual CNN over the board (12 piece planes from the mover's side, 6 residual blocks of",
                  f"64 channels, {meta['parameters']:,} parameters) joined with an MLP over the scalar features, trained with",
                  f"AdamW + one-cycle LR in PyTorch on {meta['device']}. `nn-board` sees the board plus ratings and clocks only:",
                  "no hand-built board features and no engine. `nn-full` also gets all 34 tabular features.", ""]
    lines += [
              "### Contested positions only", "",
              "A blunder can only happen where there is winning chance left to lose, so part of what the engine",
              "features buy is simply knowing the game is already decided. Restricted to positions where the player",
              f"to move has a 10–90% chance of winning ({c['positions']:,} test positions, {c['blunder_rate']:.2%} blunder rate):", "",
              "| Model | ROC-AUC | PR-AUC | Precision, riskiest 5% | Lift |", "|---|---:|---:|---:|---:|"]
    for name, s in tc.items():
        lines.append(f"| {name} | {s['roc_auc']:.3f} | {s['pr_auc']:.3f} | {s['precision_top5pct']:.1%} | {s['lift_top5pct']:.1f}× |")
    lines += ["",
              "## Where it works (gbm-full, by slice)", "",
              "| Slice | Positions | Blunder rate | ROC-AUC | PR-AUC | Lift, riskiest 5% |", "|---|---:|---:|---:|---:|---:|"]
    for k, s in r["slices"].items():
        lines.append(f"| {k} | {s['positions']:,} | {s['blunder_rate']:.2%} | {s['roc_auc']:.3f} | {s['pr_auc']:.3f} | {s['lift_top5pct']:.1f}× |")
    lines += ["", "## What drives it (permutation importance, drop in PR-AUC)", "",
              "| Feature | PR-AUC drop |", "|---|---:|"]
    lines += [f"| `{i['feature']}` | {i['pr_auc_drop']:.4f} |" for i in r["importance"][:12]]
    lines += ["", "## Calibration (gbm-full, 10 equal-size bins)", "", "| Predicted | Observed |", "|---:|---:|"]
    lines += [f"| {c['predicted']:.2%} | {c['observed']:.2%} |" for c in r["calibration"]]
    lines += ["", "## Caveats", "",
              "- Lichess only stores evaluations for games someone asked to analyse, so the sample skews toward"
              " players who review their games.",
              "- Labels inherit the depth and noise of Lichess's server-side analysis.",
              "- Rows within a game are correlated; the game-level split keeps the test estimate honest, but"
              " the same players can appear in train and test.",
              "", f"_Generated by `python -m chesspipe.ml.baseline` on {m['trained_at']} ({r['seconds'] // 60} min)._", ""]
    DOC.parent.mkdir(parents=True, exist_ok=True)
    DOC.write_text("\n".join(lines))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--max-train", type=int, default=4_000_000)
    p.add_argument("--max-eval", type=int, default=600_000)
    a = p.parse_args()
    run(a.max_train, a.max_eval)
