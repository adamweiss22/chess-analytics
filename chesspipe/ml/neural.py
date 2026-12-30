"""Neural blunder-risk model: a small residual CNN over the board, plus the
tabular features, trained with PyTorch (Apple GPU via MPS when available).

Two variants answer two questions:
  nn-board   board planes + ratings/clocks only: no hand-built board features
             and no engine input. Can the network learn the board features
             itself? Compare with gbm-context and gbm-no-engine.
  nn-full    board planes + all 34 features. Does it beat the best trees?
             Compare with gbm-full, and with the average of the two.

    python -m chesspipe.ml.neural --variant nn-full --epochs 3
Writes data/models/blunder_<variant>.pt and data/models/blunder_nn_metrics.json,
then regenerates docs/blunder_model.md.
"""
import argparse
import datetime as dt
import json
import time

import joblib
import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F
from sklearn.metrics import average_precision_score

from . import features as fx
from .baseline import DOC, MODELS, SEED, metrics, write_doc
from .dataset import SILVER
from .tensors import encode_fens

VARIANTS = {"nn-board": fx.CONTEXT, "nn-full": fx.FEATURES}
NN_METRICS = MODELS / "blunder_nn_metrics.json"


# ---------------------------------------------------------------- data
def load(split, cols, max_rows=None):
    cols_needed = list(dict.fromkeys(["fen", "is_blunder", "time_class", "win_before"] + fx.FEATURES))
    df = pd.read_parquet(SILVER / f"split={split}", columns=cols_needed)
    if max_rows and len(df) > max_rows:
        df = df.sample(max_rows, random_state=SEED)
    bb, flags = encode_fens(df["fen"].tolist())
    scal = np.concatenate([df[cols].to_numpy(np.float32), flags.astype(np.float32)], axis=1)
    return {"bb": torch.from_numpy(bb), "x": torch.from_numpy(scal),
            "y": torch.from_numpy(df["is_blunder"].to_numpy(np.float32)),
            "df": df.drop(columns=["fen"])}


def planes(bb, shifts):
    """[B,12] int64 bitboards -> [B,12,8,8] float planes, on whatever device bb is on."""
    return ((bb.unsqueeze(-1) >> shifts) & 1).to(torch.float32).view(-1, 12, 8, 8)


# ---------------------------------------------------------------- model
class Block(nn.Module):
    def __init__(self, ch):
        super().__init__()
        self.c1, self.b1 = nn.Conv2d(ch, ch, 3, padding=1, bias=False), nn.BatchNorm2d(ch)
        self.c2, self.b2 = nn.Conv2d(ch, ch, 3, padding=1, bias=False), nn.BatchNorm2d(ch)

    def forward(self, x):
        y = F.relu(self.b1(self.c1(x)))
        return F.relu(x + self.b2(self.c2(y)))


class BlunderNet(nn.Module):
    def __init__(self, n_scalar, ch=64, blocks=6):
        super().__init__()
        self.stem = nn.Sequential(nn.Conv2d(12, ch, 3, padding=1, bias=False), nn.BatchNorm2d(ch), nn.ReLU())
        self.tower = nn.Sequential(*[Block(ch) for _ in range(blocks)])
        self.squeeze = nn.Sequential(nn.Conv2d(ch, 8, 1, bias=False), nn.BatchNorm2d(8), nn.ReLU())
        self.scalar = nn.Sequential(nn.Linear(n_scalar, 64), nn.ReLU())
        self.head = nn.Sequential(nn.Linear(8 * 64 + 64, 256), nn.ReLU(), nn.Dropout(0.1), nn.Linear(256, 1))

    def forward(self, p, x):
        b = self.squeeze(self.tower(self.stem(p))).flatten(1)
        return self.head(torch.cat([b, self.scalar(x)], 1)).squeeze(1)


# ---------------------------------------------------------------- training
def device():
    return torch.device("mps" if torch.backends.mps.is_available() else
                        "cuda" if torch.cuda.is_available() else "cpu")


@torch.no_grad()
def predict(model, data, mean, std, dev, batch=8192):
    model.eval()
    shifts = torch.arange(64, device=dev)
    out = []
    for i in range(0, len(data["y"]), batch):
        bb = data["bb"][i:i + batch].to(dev)
        x = ((data["x"][i:i + batch] - mean) / std).to(dev)
        out.append(torch.sigmoid(model(planes(bb, shifts), x)).float().cpu())
    return torch.cat(out).numpy()


def train(variant, epochs, max_train, batch, lr):
    torch.manual_seed(SEED)
    dev, cols, t0 = device(), VARIANTS[variant], time.time()
    tr = load("train", cols, max_train)
    va = load("val", cols, 600_000)
    print(f"[neural] {variant}: {len(tr['y']):,} train / {len(va['y']):,} val positions on {dev} "
          f"(encoded in {time.time() - t0:.0f}s)", flush=True)
    mean, std = tr["x"].mean(0), tr["x"].std(0).clamp_min(1e-6)
    model = BlunderNet(tr["x"].shape[1]).to(dev)
    print(f"[neural] {sum(p.numel() for p in model.parameters()):,} parameters", flush=True)
    steps = epochs * (len(tr["y"]) // batch)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=steps, pct_start=0.1)
    shifts = torch.arange(64, device=dev)
    xn = (tr["x"] - mean) / std
    history, best, best_state, step = [], -1.0, None, 0
    evals_per_epoch = 2
    eval_every = max(1, (len(tr["y"]) // batch) // evals_per_epoch)
    for ep in range(epochs):
        perm = torch.randperm(len(tr["y"]))
        model.train()
        running = 0.0
        for k in range(len(tr["y"]) // batch):
            idx = perm[k * batch:(k + 1) * batch]
            p = planes(tr["bb"][idx].to(dev), shifts)
            loss = F.binary_cross_entropy_with_logits(model(p, xn[idx].to(dev)), tr["y"][idx].to(dev))
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
            sched.step()
            step += 1
            running += loss.item() if k % 50 == 0 else 0
            if step % eval_every == 0:
                pv = predict(model, va, mean, std, dev)
                ap = average_precision_score(va["y"].numpy(), pv)
                history.append({"step": step, "epoch": round(step / (len(tr["y"]) // batch), 2),
                                "val_pr_auc": round(float(ap), 4), "minutes": round((time.time() - t0) / 60, 1)})
                print(f"[neural]   step {step:,}/{steps:,}  val PR-AUC {ap:.4f}  ({history[-1]['minutes']} min)", flush=True)
                if ap > best:
                    best, best_state = ap, {k2: v.detach().cpu().clone() for k2, v in model.state_dict().items()}
                model.train()
    model.load_state_dict(best_state)
    return model, mean, std, history, len(tr["y"])


def save_checkpoint(variant, model, mean, std, history, n_train, args):
    meta = {"trained_at": dt.datetime.now().isoformat(timespec="seconds"), "torch": str(torch.__version__),
            "device": str(device()), "epochs": args.epochs, "batch": args.batch, "lr": args.lr,
            "n_train": n_train, "parameters": sum(q.numel() for q in model.parameters()),
            "scalar_features": VARIANTS[variant] + ["castle_us_k", "castle_us_q", "castle_them_k", "castle_them_q", "en_passant"]}
    MODELS.mkdir(parents=True, exist_ok=True)
    path = MODELS / f"blunder_{variant}.pt"
    torch.save({"state_dict": model.state_dict(), "mean": mean, "std": std, "meta": meta, "history": history}, path)
    print(f"[neural] saved {path}", flush=True)
    return path


def load_checkpoint(variant):
    ck = torch.load(MODELS / f"blunder_{variant}.pt", map_location="cpu")
    model = BlunderNet(len(ck["meta"]["scalar_features"]))
    model.load_state_dict(ck["state_dict"])
    return model.to(device()), ck


def evaluate(variant):
    dev = device()
    model, ck = load_checkpoint(variant)
    mean, std = ck["mean"], ck["std"]
    te = load("test", VARIANTS[variant])
    p = predict(model, te, mean, std, dev)
    y, df = te["y"].numpy(), te["df"]
    contested = ((df["win_before"] >= 10) & (df["win_before"] <= 90)).to_numpy()
    res = {"test": metrics(y, p), "test_contested": metrics(y[contested], p[contested])}
    if variant == "nn-full":
        g = joblib.load(MODELS / "blunder_gbm-full.joblib")
        pg = g["model"].predict_proba(df[g["features"]].astype("float32"))[:, 1]
        pe = (p + pg) / 2
        res["ensemble"] = {"test": metrics(y, pe), "test_contested": metrics(y[contested], pe[contested])}
    res["history"], res["meta"] = ck["history"], ck["meta"]
    allres = json.loads(NN_METRICS.read_text()) if NN_METRICS.exists() else {}
    allres[variant] = res
    NN_METRICS.write_text(json.dumps(allres, indent=2))
    write_doc(json.loads((MODELS / "blunder_metrics.json").read_text()))
    print(f"[neural] {variant} test: {res['test']}")
    if "ensemble" in res:
        print(f"[neural] ensemble test: {res['ensemble']['test']}")
    print(f"[neural] -> {DOC}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", choices=list(VARIANTS), default="nn-full")
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--max-train", type=int, default=None)
    ap.add_argument("--batch", type=int, default=1024)
    ap.add_argument("--lr", type=float, default=2e-3)
    ap.add_argument("--eval-only", action="store_true", help="evaluate the saved checkpoint")
    a = ap.parse_args()
    if not a.eval_only:
        m, mean, std, hist, n = train(a.variant, a.epochs, a.max_train, a.batch, a.lr)
        save_checkpoint(a.variant, m, mean, std, hist, n, a)   # saved before evaluation
    evaluate(a.variant)
