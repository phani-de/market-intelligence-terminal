"""Build mock/telegram_channels.json from saved t.me channel pages in tests/fixtures.

The posts are real public posts saved on 30-31 Dec 2026; the channel ids are
made up. The app replays them as MOCK data so the account reader can be tested
end to end without logging in. Run: python tools/build_mock_telegram.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from mit.ingest import telegram_public  # noqa: E402

FILES = {
    "share_market_news_livee": ("newchannel_share_market_news_livee_2026-12-31.html", 900001),
    "MarketIndexViews": ("telegram_MarketIndexViews_2026-12-31.html", 900002),
    "cnbc_tv18": ("telegram_cnbc_tv18_2026-12-31.html", 900003),
    "moneycontrolcom": ("telegram_moneycontrolcom_2026-12-31.html", 900004),
}

out = {"note": "MOCK DATA: saved public posts from 30-31 Dec 2026 with made-up channel ids. Not live.",
       "channels": []}
for name, (fn, cid) in FILES.items():
    items = telegram_public.parse((ROOT / "tests" / "fixtures" / fn).read_text(encoding="utf-8"), name)
    msgs = [{"id": int(i.source_id), "date": i.time_ist.isoformat(),
             "text": (i.text or i.headline)} for i in sorted(items, key=lambda x: x.time_ist)]
    out["channels"].append({"username": name.lower(), "id": cid, "access_hash": cid * 7, "title": name,
                            "allowlisted": True, "messages": msgs})
# A channel that is NOT on the allowlist and a message that claims a different channel id:
# both must be dropped by the reader. Used by the tests and visible in the reader's health counts.
out["channels"].append({"username": "not_authorised_channel", "id": 900099, "access_hash": 1, "title": "Not authorised",
                        "allowlisted": False, "messages": [{"id": 1, "date": "2026-12-31T10:00:00+05:30",
                                                             "text": "MOCK: this must never be read"}]})
out["spoofed"] = {"inject_into": "marketindexviews", "claims_channel_id": 900099,
                  "message": {"id": 999999, "date": "2026-12-31T10:00:00+05:30", "text": "MOCK: spoofed channel id"}}
(ROOT / "mock").mkdir(exist_ok=True)
(ROOT / "mock" / "telegram_channels.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
print({c["username"]: len(c["messages"]) for c in out["channels"]})
