"""Rule scorer against hand labels from 30-31 Dec 2026 (precision/recall must not drop below the recorded level)."""
import csv
from pathlib import Path

from mit import pipeline
from mit.analysis.symbols import SymbolMaster
from mit.ingest import nse, telegram_public

FX = Path(__file__).resolve().parent / "fixtures"


def evaluate(items, labels_file):
    labels = {r["uid"]: int(r["label"]) for r in csv.DictReader(open(FX / labels_file, encoding="utf-8"))}
    pipeline.analyse_items(items, SymbolMaster())
    tp = fp = fn = 0
    for it in items:
        y = labels.get(it.uid)
        if y is None:
            continue
        p = int(it.price_moving)
        tp += p and y; fp += p and not y; fn += (not p) and y
    return (tp / (tp + fp) if tp + fp else 0), (tp / (tp + fn) if tp + fn else 0)


def test_holdout_set():
    html = (FX / "holdout_MarketIndexViews_2026-12-30.html").read_text(encoding="utf-8")
    prec, rec = evaluate(telegram_public.parse(html, "MarketIndexViews"), "labels_holdout_2026-12-30.csv")
    assert prec >= 0.99 and rec >= 0.74, (prec, rec)


def test_share_market_news_livee_set():
    html = (FX / "newchannel_share_market_news_livee_2026-12-31.html").read_text(encoding="utf-8")
    prec, rec = evaluate(telegram_public.parse(html, "share_market_news_livee"), "labels_smnl_2026-12-31.csv")
    assert prec >= 0.79 and rec >= 0.99, (prec, rec)
