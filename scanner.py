"""MEXC futures RSI scanner: email alerts + data for the web page."""
import json, os, smtplib, ssl, threading, time
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
import requests

# ---- settings (change these) ----
TIMEFRAME  = "Min5"   # Min1, Min5, Min15, Min30, Min60, Hour4, Day1
RSI_PERIOD = 14
LOW, HIGH  = 25, 75   # alert at or below LOW, or at or above HIGH
COOLDOWN   = 10 * 60  # seconds a coin stays quiet after an alert
QUOTE      = "USDT"   # "" = every quote currency
MIN_VOLUME = 10000    # skip coins with less 24h volume (0 = keep all)

API = "https://contract.mexc.com/api/v1/contract"   # futures
SECONDS = {"Min1": 60, "Min5": 300, "Min15": 900, "Min30": 1800,
           "Min60": 3600, "Hour4": 14400, "Day1": 86400}
lock = threading.Lock()
next_call = 0.0

def get(path, **params):
    """GET from MEXC, at most about 8 requests per second."""
    global next_call
    with lock:
        time.sleep(max(0, next_call - time.time()))
        next_call = time.time() + 0.12   # futures limit is 20 per 2 seconds
    r = requests.get(API + path, params=params, timeout=15)
    r.raise_for_status()
    return r.json()["data"]

def rsi(closes):
    """Wilder's RSI (same method TradingView uses)."""
    changes = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(c, 0) for c in changes[:RSI_PERIOD]) / RSI_PERIOD
    loss = sum(max(-c, 0) for c in changes[:RSI_PERIOD]) / RSI_PERIOD
    for c in changes[RSI_PERIOD:]:
        gain = (gain * (RSI_PERIOD - 1) + max(c, 0)) / RSI_PERIOD
        loss = (loss * (RSI_PERIOD - 1) + max(-c, 0)) / RSI_PERIOD
    if gain + loss == 0:   # price did not move
        return 50.0
    return 100 * gain / (gain + loss)

def check(symbol):
    try:
        start = int(time.time()) - 200 * SECONDS[TIMEFRAME]   # last 200 candles
        closes = get(f"/kline/{symbol}", interval=TIMEFRAME, start=start)["close"]
        if len(closes) <= RSI_PERIOD:   # coin too new
            return None
        return {"symbol": symbol, "rsi": round(rsi(closes), 1), "price": closes[-1]}
    except Exception:
        return None                     # skip a broken pair

def send_email(rows):
    msg = EmailMessage()
    msg["Subject"] = f"RSI alert: {len(rows)} coin(s) on {TIMEFRAME}"
    msg["From"] = msg["To"] = os.environ["EMAIL"]
    msg.set_content("\n".join(f"{r['symbol']}  RSI {r['rsi']}  price {r['price']}" for r in rows))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as s:
        s.login(os.environ["EMAIL"], os.environ["APP_PASSWORD"])
        s.send_message(msg)

def scan():
    tickers = get("/ticker")        # one call lists every futures contract
    symbols = [t["symbol"] for t in tickers
               if t["symbol"].endswith(QUOTE) and float(t.get("amount24") or 0) >= MIN_VOLUME]
    with ThreadPoolExecutor(8) as pool:
        results = [r for r in pool.map(check, symbols) if r]
    if not results:
        raise RuntimeError("No data from MEXC")
    hits = sorted((r for r in results if r["rsi"] <= LOW or r["rsi"] >= HIGH), key=lambda r: r["rsi"])

    # cooldown: remember when each coin was last emailed
    os.makedirs("docs", exist_ok=True)
    try:
        with open("docs/state.json") as f:
            state = json.load(f)
    except (FileNotFoundError, ValueError):
        state = {}
    now = time.time()
    fresh = [r for r in hits if now - state.get(r["symbol"], 0) >= COOLDOWN]

    # save the web page data first, so it updates even if email fails
    with open("docs/data.json", "w") as f:
        json.dump({"time": int(now), "timeframe": TIMEFRAME, "scanned": len(results), "coins": hits}, f)

    if fresh:
        send_email(fresh)
        state.update({r["symbol"]: now for r in fresh})
    state = {k: v for k, v in state.items() if now - v < COOLDOWN}
    with open("docs/state.json", "w") as f:
        json.dump(state, f)
    print(f"Scanned {len(results)}, matched {len(hits)}, emailed {len(fresh)}")

if __name__ == "__main__":
    if os.environ.get("LOOP"):   # Colab: keep scanning
        while True:
            try:
                scan()
            except Exception as e:
                print("Error:", e)
            time.sleep(300)
    else:                        # GitHub: scan once
        scan()
