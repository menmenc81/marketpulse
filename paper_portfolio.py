# paper_portfolio.py - תיק ניסיוני: מדמה מה היה קורה למי שפועל בדיוק לפי כללי המערכת, כולל עמלות ומס.
#
# זו המדידה האמיתית היחידה של הכלי. איתות בודד נמדד לבדו ולא אומר כלום על תיק: כאן יש כסף התחלתי,
# מקסימום פוזיציות, תקרת חשיפה, עמלה על כל קנייה ומכירה ומס רווח הון, ועקומת שווי מול קרן מחקה S&P 500.
# הנתונים נשמרים ב-paper_portfolio.json. כל איתות חדש שנרשם ביומן נכנס לתיק במחיר הכניסה שלו (אם יש מקום),
# ונסגר כשהאיתות נסגר ביומן (סטופ, יעד או פקיעה).
import hashlib
import json
import os
from datetime import datetime, timedelta

import yfinance as yf

STATE_FILE = "paper_portfolio.json"
START_CAPITAL = 25000.0
COMMISSION = 0.01            # 1% על כל קנייה ועל כל מכירה
TAX_RATE = 0.25              # מס רווח הון (חשבון רגיל; בקרן השתלמות המס שונה)
PAUSE_DD = 0.10              # ירידה מהשיא שבה נעצרות כניסות חדשות
RESUME_DD = 0.07             # חזרה מתחת לירידה הזו מחדשת כניסות
MIN_TRADE = 150.0            # סכום מינימלי לפתיחת פוזיציה (₪)
FREEZE_WEEKS = 8


def load():
    if os.path.exists(STATE_FILE):
        try:
            return json.load(open(STATE_FILE, encoding="utf-8"))
        except Exception as e:
            print(f"תיק ניסיוני: קובץ פגום, מתחיל מחדש ({e})")
    return None


def save(state):
    json.dump(state, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def _spy_close():
    try:
        h = yf.Ticker("SPY").history(period="5d", auto_adjust=False).dropna(subset=["Close"])
        return float(h["Close"].iloc[-1])
    except Exception as e:
        print(f"תיק ניסיוני: לא ניתן לטעון S&P 500: {e}")
        return None


def new_state(today, rules_hash):
    spy = _spy_close()
    return {"start_date": today, "start_capital": START_CAPITAL, "cash": START_CAPITAL, "positions": [], "closed": [],
            "history": [], "peak": START_CAPITAL, "paused": False, "realized_pnl": 0.0, "fees_paid": 0.0,
            "spy_start": spy, "rules_hash": rules_hash, "rules_since": today,
            "freeze_until": (datetime.strptime(today, "%Y-%m-%d") + timedelta(weeks=FREEZE_WEEKS)).strftime("%Y-%m-%d"),
            "rules_note": ""}


def fingerprint(consts):
    return hashlib.sha1(json.dumps(consts, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:10]


def init_or_check(state, today, consts):
    # אם הכללים השתנו מאז ההתחלה, מסמנים זאת: המדגם מתחיל מחדש, ואי אפשר להשוות לתקופה הקודמת
    h = fingerprint(consts)
    if state is None:
        return new_state(today, h)
    if state.get("rules_hash") != h:
        state["rules_hash"] = h
        state["rules_since"] = today
        state["freeze_until"] = (datetime.strptime(today, "%Y-%m-%d") + timedelta(weeks=FREEZE_WEEKS)).strftime("%Y-%m-%d")
        state["rules_note"] = f"הכללים שונו ב-{today}: מדידת הכללים החדשים מתחילה מחדש (הקפאה עד {state['freeze_until']})."
        print("תיק ניסיוני: " + state["rules_note"])
    return state


def _entry_for(log, ticker, date, version):
    for r in log:
        if r["ticker"] == ticker and r["date"] == date and r.get("v") == version:
            return r
    return None


def value_of(pos):
    return pos["amount"] * (1 + (pos.get("last_mtm") or 0.0) / 100)


def equity(state):
    return state["cash"] + sum(value_of(p) for p in state["positions"])


def process_exits(state, log, version):
    # מעדכן שווי של פוזיציות פתוחות לפי הלוג, וסוגר את מי שהאיתות שלהן נסגר
    still = []
    for p in state["positions"]:
        r = _entry_for(log, p["ticker"], p["entry_date"], version)
        if r is None:
            still.append(p)
            continue
        if r["status"] == "open":
            if r.get("mtm") is not None:
                p["last_mtm"] = r["mtm"]
            still.append(p)
            continue
        ret = r.get("ret", 0.0)
        proceeds = p["amount"] * (1 + ret / 100)
        fee = proceeds * COMMISSION
        net = proceeds - fee
        pnl = net - p["gross"]
        state["cash"] += net
        state["fees_paid"] += fee
        state["realized_pnl"] += pnl
        state["closed"].append({"ticker": p["ticker"], "entry_date": p["entry_date"], "exit_date": r.get("closed"),
                                "status": r["status"], "gross_in": round(p["gross"], 2), "net_out": round(net, 2),
                                "pnl": round(pnl, 2), "ret_pct": round(pnl / p["gross"] * 100, 2)})
    state["positions"] = still


def exposure_info(state):
    eq = equity(state)
    held = sum(value_of(p) for p in state["positions"])
    return {"equity": eq, "held_pct": held / eq * 100 if eq else 0.0, "n": len(state["positions"]),
            "by_ticker": {p["ticker"]: value_of(p) / eq * 100 for p in state["positions"]} if eq else {},
            "tickers": {p["ticker"] for p in state["positions"]}, "paused": bool(state.get("paused"))}


def update_pause(state):
    eq = equity(state)
    state["peak"] = max(state.get("peak", eq), eq)
    dd = 1 - eq / state["peak"] if state["peak"] else 0.0
    if not state.get("paused") and dd >= PAUSE_DD:
        state["paused"] = True
        print(f"תיק ניסיוני: ירידה של {dd * 100:.1f}% מהשיא. כניסות חדשות נעצרות.")
    elif state.get("paused") and dd <= RESUME_DD:
        state["paused"] = False
        print("תיק ניסיוני: התיק התאושש, כניסות חדשות מתחדשות.")


def enter_new(state, log, top, today, version):
    held = {p["ticker"] for p in state["positions"]}
    entered = []
    if state.get("paused"):
        return entered
    for p in top:
        if p["direction"] != "buy" or p["ticker"] in held or not p.get("position_pct"):
            continue
        r = _entry_for(log, p["ticker"], today, version)
        if r is None or r["status"] != "open":
            continue
        eq = equity(state)
        gross = min(state["cash"], eq * p["position_pct"] / 100)
        if gross < MIN_TRADE:
            continue
        fee = gross * COMMISSION
        state["cash"] -= gross
        state["fees_paid"] += fee
        state["positions"].append({"ticker": p["ticker"], "entry_date": today, "gross": gross, "amount": gross - fee,
                                   "last_mtm": 0.0})
        held.add(p["ticker"])
        entered.append(p["ticker"])
    return entered


def record(state, today):
    eq = equity(state)
    update_pause(state)
    spy = _spy_close()
    spy_eq = None
    if spy and state.get("spy_start"):
        spy_eq = state["start_capital"] * (1 - COMMISSION) * spy / state["spy_start"]
    row = {"date": today, "equity": round(eq, 2), "spy_equity": round(spy_eq, 2) if spy_eq else None,
           "cash": round(state["cash"], 2), "n": len(state["positions"])}
    hist = [h for h in state["history"] if h["date"] != today]
    hist.append(row)
    state["history"] = hist[-400:]


def summary(state):
    eq = equity(state)
    start = state["start_capital"]
    unreal = sum(value_of(p) - p["gross"] for p in state["positions"])
    # אם סוגרים הכול היום: עמלת מכירה ומס על הרווח (אם יש)
    sell_fee = sum(value_of(p) for p in state["positions"]) * COMMISSION
    pre_tax = eq - sell_fee
    tax = TAX_RATE * max(0.0, pre_tax - start)
    last = state["history"][-1] if state["history"] else {}
    spy_eq = last.get("spy_equity")
    held = sum(value_of(p) for p in state["positions"])
    return {"equity": eq, "ret_pct": (eq / start - 1) * 100, "net_after_tax": pre_tax - tax,
            "net_ret_pct": ((pre_tax - tax) / start - 1) * 100, "spy_equity": spy_eq,
            "spy_ret_pct": (spy_eq / start - 1) * 100 if spy_eq else None,
            "n": len(state["positions"]), "exposure_pct": held / eq * 100 if eq else 0, "fees": state["fees_paid"],
            "closed_n": len(state["closed"]), "paused": bool(state.get("paused")), "unrealized": unreal,
            "days": len(state["history"]), "start_date": state["start_date"], "freeze_until": state.get("freeze_until"),
            "dd_pct": (1 - eq / state["peak"]) * 100 if state.get("peak") else 0.0, "note": state.get("rules_note", "")}


def lines(state):
    # שורות קצרות לטלגרם ולדשבורד
    s = summary(state)
    out = [f"תיק ניסיוני (כללי המערכת, עמלה {COMMISSION * 100:g}% לפעולה, {s['days']} ימים): "
           f"שווי {s['equity']:,.0f} ₪ ({s['ret_pct']:+.1f}%), אחרי מכירה ומס כ-{s['net_after_tax']:,.0f} ₪ ({s['net_ret_pct']:+.1f}%)."]
    if s["spy_ret_pct"] is not None:
        out.append(f"קרן מחקה S&P 500 באותה תקופה (כולל עמלת קנייה): {s['spy_ret_pct']:+.1f}%. "
                   f"עמלות ששולמו בתיק: {s['fees']:,.0f} ₪.")
    if s["paused"]:
        out.append(f"כניסות חדשות עצורות: התיק ירד {s['dd_pct']:.0f}% מהשיא.")
    if s["note"]:
        out.append(s["note"])
    return out


def build_html(state, esc):
    s = summary(state)
    items = "".join(f"<p>{esc(x)}</p>" for x in lines(state))
    conclusion = ("מעט מדי זמן למסקנה: צריך לפחות 8 שבועות ומספר עסקאות סגורות." if s["days"] < 40 or s["closed_n"] < 10
                  else ("התיק מנצח את הקרן המחקה אחרי עלויות." if s["spy_ret_pct"] is not None and s["net_ret_pct"] > s["spy_ret_pct"]
                        else "התיק לא מנצח את הקרן המחקה אחרי עלויות."))
    pos_rows = "".join(f'<tr><td class="mono">{esc(p["ticker"])}</td><td>{p["entry_date"]}</td><td>{p["gross"]:,.0f} ₪</td>'
                       f'<td>{p.get("last_mtm") or 0:+.1f}%</td></tr>' for p in state["positions"]) or '<tr><td colspan="4">אין פוזיציות פתוחות</td></tr>'
    closed_rows = "".join(f'<tr><td class="mono">{esc(c["ticker"])}</td><td>{esc(c["status"])}</td><td>{c["pnl"]:+,.0f} ₪</td>'
                          f'<td>{c["ret_pct"]:+.1f}%</td></tr>' for c in state["closed"][-10:]) or '<tr><td colspan="4">עדיין לא נסגרו עסקאות</td></tr>'
    return (f'<div class="section-head">התיק הניסיוני</div><div class="mine">{items}'
            f'<p class="act">מסקנה: {esc(conclusion)} הכללים מוקפאים עד {esc(s["freeze_until"])}.</p></div>'
            f'<details class="box"><summary>פוזיציות ועסקאות בתיק הניסיוני</summary>'
            f'<table class="rtab"><tr><th>נייר</th><th>כניסה</th><th>סכום</th><th>רווח/הפסד</th></tr>{pos_rows}</table>'
            f'<table class="rtab"><tr><th>נסגר</th><th>סיבה</th><th>רווח נקי</th><th>תשואה</th></tr>{closed_rows}</table></details>')
