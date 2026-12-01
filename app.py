import html
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlparse

import altair as alt
import numpy as np
import pandas as pd
import requests
import streamlit as st
from dotenv import load_dotenv
from requests import RequestException

from planning import INFLATION, NOMINAL_RETURN, build_snapshot

load_dotenv()

CACHE = Path("cache.json")
HOME_FILE = Path(__file__).with_name("home.json")
PLAN_FILE = Path(__file__).with_name("planning.json")
HOME_ADDRESS = "483 Gaillardia Way, Acworth, GA 30102"
HOME_APR = 3.99
CACHE_HOURS = 6
DAYS_BACK = 90

GREEN = "#2EE59D"
BLUE = "#3D8BFF"
RED = "#FF4D5A"
INK = "#E8EEF6"
MUTED = "#93A4B8"


def fetch():
    url = urlparse(os.environ["SIMPLEFIN_ACCESS_URL"])
    base = f"{url.scheme}://{url.hostname}{url.path}"
    # Stay inside SimpleFIN's 90-day cap so the response isn't clipped.
    start = int(time.time()) - DAYS_BACK * 86400 + 6 * 3600
    r = requests.get(
        f"{base}/accounts",
        params={"start-date": start, "pending": 1, "version": 2},
        auth=(url.username, url.password),
        timeout=60,
    )
    r.raise_for_status()
    data = r.json()
    data["_fetched"] = time.time()
    CACHE.write_text(json.dumps(data))
    return data


def load(force=False):
    if not force and CACHE.exists():
        data = json.loads(CACHE.read_text())
        if time.time() - data["_fetched"] < CACHE_HOURS * 3600:
            return data
    return fetch()


def institution_name(account, connections):
    org = account.get("org") if isinstance(account.get("org"), dict) else {}
    if org.get("name"):
        return title_caps(org["name"])
    if account.get("conn_name"):
        return title_caps(account["conn_name"])
    conn_id = str(account.get("conn_id") or "")
    for conn in connections or []:
        if str(conn.get("conn_id") or "") == conn_id:
            return title_caps(conn.get("org_name") or conn.get("name") or "?")
    return "?"


def account_identity(account, index):
    return str(account.get("id") or index)


def to_frames(data):
    accts, txns = [], []
    connections = data.get("connections") or []
    for index, a in enumerate(data["accounts"]):
        inst = institution_name(a, connections)
        name = clean_label(a["name"])
        if "rocket" in inst.lower():
            name = "Mortgage"
        accts.append({
            "Id": account_identity(a, index),
            "Institution": inst,
            "Account": name,
            "Currency": a.get("currency") or "USD",
            "Balance": float(a["balance"]),
            "Available": float(a["available-balance"]) if a.get("available-balance") else None,
            "As of": datetime.fromtimestamp(a["balance-date"]),
        })
        for t in a.get("transactions", []):
            ts = t.get("posted") or t.get("transacted_at") or 0
            txns.append({
                "Date": datetime.fromtimestamp(ts),
                "Institution": inst,
                "Account": name,
                "Description": clean_label(t.get("description", "")),
                "Amount": float(t["amount"]),
                "Pending": bool(t.get("pending", False)),
            })
    tx = pd.DataFrame(txns)
    if not tx.empty:
        tx = tx.sort_values("Date", ascending=False)
    return pd.DataFrame(accts), tx


def load_plan():
    blank = {"birth_year": 0, "birth_month": 8, "birth_day": 24}
    if not PLAN_FILE.exists():
        return blank
    try:
        saved = json.loads(PLAN_FILE.read_text())
    except json.JSONDecodeError:
        return blank
    year = int(saved.get("birth_year") or 0)
    if year < 1940 or year > 2010:
        year = 0
    month = int(saved.get("birth_month") or 8)
    day = int(saved.get("birth_day") or 24)
    if month < 1 or month > 12 or day < 1 or day > 31:
        month, day = 8, 24
    return {"birth_year": year, "birth_month": month, "birth_day": day}


def save_plan(year):
    current = load_plan()
    PLAN_FILE.write_text(json.dumps({
        "birth_year": int(year),
        "birth_month": current["birth_month"],
        "birth_day": current["birth_day"],
    }))


def years_from_now(years):
    if years is None or years <= 0:
        return "Already this age."
    months_total = int(round(years * 12))
    whole, months = divmod(months_total, 12)
    parts = []
    if whole:
        parts.append(f"{whole} year" if whole == 1 else f"{whole} years")
    if months:
        parts.append(f"{months} month" if months == 1 else f"{months} months")
    if not parts:
        return "Already this age."
    return f"{', '.join(parts)} from now."


def load_home():
    blank = {"house": 0.0, "mortgage": 0.0, "apr": HOME_APR, "address": HOME_ADDRESS, "note": ""}
    if not HOME_FILE.exists():
        return blank
    try:
        saved = json.loads(HOME_FILE.read_text())
    except json.JSONDecodeError:
        return blank
    return {
        "house": max(0.0, float(saved.get("house") or 0)),
        "mortgage": max(0.0, float(saved.get("mortgage") or 0)),
        "apr": max(0.0, float(saved.get("apr") or 0)) or HOME_APR,
        "address": str(saved.get("address") or HOME_ADDRESS),
        "note": str(saved.get("note") or ""),
    }


def with_home(accts):
    saved = load_home()
    now = datetime.now()
    rows = []
    if saved["house"] > 0:
        rows.append({
            "Id": "manual-house",
            "Institution": "Home",
            "Account": "House",
            "Currency": "USD",
            "Balance": saved["house"],
            "Available": None,
            "As of": now,
            "Address": saved["address"],
            "Note": saved["note"],
            "Apr": saved["apr"],
        })
    if saved["mortgage"] > 0:
        rows.append({
            "Id": "manual-mortgage",
            "Institution": "Home",
            "Account": "Mortgage",
            "Currency": "USD",
            "Balance": -saved["mortgage"],
            "Available": None,
            "As of": now,
        })
    if not rows:
        return accts
    return pd.concat([accts, pd.DataFrame(rows)], ignore_index=True)


def format_apr(value):
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return f"{text}%"


def top_bar():
    if "blur_money" not in st.session_state:
        st.session_state["blur_money"] = False
    name, privacy, action = st.columns([4.2, 1.15, 1.15], vertical_alignment="center")
    with name:
        st.markdown("<div class='brand'>JoeMoney</div>", unsafe_allow_html=True)
        updated_slot = st.empty()
    with privacy:
        hidden = st.session_state["blur_money"]
        if st.button(
            "Show amounts" if hidden else "Blur amounts",
            icon=":material/visibility:" if hidden else ":material/visibility_off:",
            width="stretch",
        ):
            st.session_state["blur_money"] = not hidden
            st.rerun()
    with action:
        refresh = st.button(
            "Refresh now",
            type="primary",
            icon=":material/refresh:",
            width="stretch",
        )
    return refresh, updated_slot


def clean_label(value):
    return " ".join(str(value).replace("\ufffd", " ").split())


_MINOR_WORDS = {"a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "of", "on", "or", "the", "to", "vs", "via"}
_ACRONYMS = {"cma", "ira"}


def title_caps(value):
    text = clean_label(value)
    first = True

    def repl(match):
        nonlocal first
        word = match.group(0)
        is_first = first
        first = False
        lower = word.lower()
        if lower in _ACRONYMS:
            return lower.upper()
        if any(c.islower() for c in word) and any(c.isupper() for c in word):
            return word
        if len(word) >= 3 and set(word.lower()) == {"x"}:
            return word
        if match.start() > 0 and text[match.start() - 1] == "." and word.islower():
            return word
        if not is_first and lower in _MINOR_WORDS:
            return lower
        return lower[:1].upper() + lower[1:]

    return re.sub(r"[A-Za-z]+", repl, text)


def asset_label(name):
    text = clean_label(name)
    text = re.sub(r"(?:\s*[\(\[][xX*\d.\-–—\s]{2,}[\)\]])+$", "", text)
    text = re.sub(r"(?:\s*(?:\.{2,}|…+|[xX*]{2,})\s*[\d\-]+)+$", "", text)
    text = re.sub(r"\s*[-–—]\s*\d{3,6}$", "", text)
    text = re.sub(r"\s+\d{3,6}$", "", text)
    text = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", " ", text)
    text = text.strip(" -–—")
    text = title_caps(text or clean_label(name))
    return text or clean_label(name)


def redact_account_numbers(text):
    original = clean_label(text)
    text = asset_label(original)
    text = re.sub(r"[\(\[][xX*\d.\-–—\s]{2,}[\)\]]", "", text)
    text = re.sub(r"(?:\.{2,}|…+|[xX*]{2,})\d{3,5}(?!\d)", "", text)
    text = re.sub(r"\bending in\s+\d{2,6}\b", "", text, flags=re.I)
    text = re.sub(r"#(?=\s|$)", "", text)
    text = re.sub(r"\b(?:CO ID|ID)\s*:\s*(?=\s|$)", "", text, flags=re.I)
    text = re.sub(r"\s{2,}", " ", text).strip(" -–—,")
    text = title_caps(text or original)
    return text or original


def money(value):
    if value is None or pd.isna(value):
        return "—"
    value = float(value)
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(value):,.2f}"


def tone(value):
    if value > 0:
        return GREEN
    if value < 0:
        return RED
    return INK


def monthly_frame(tx):
    dated = tx.assign(Month=tx.Date.dt.to_period("M").dt.to_timestamp())
    incoming = dated.loc[dated.Amount > 0].groupby("Month").Amount.sum()
    outgoing = -dated.loc[dated.Amount < 0].groupby("Month").Amount.sum()
    frame = pd.DataFrame({"In": incoming, "Out": outgoing}).fillna(0).sort_index()
    frame.index.name = "Month"
    return frame.reset_index()


def monthly_chart(frame):
    long = frame.melt("Month", var_name="Flow", value_name="Dollars")
    hidden = bool(st.session_state.get("blur_money"))
    y_axis = alt.Axis(format="$,.0f", title=None, labels=not hidden)
    tips = [
        alt.Tooltip("Month:T", timeUnit="yearmonth", title="Month", format="%B %Y"),
        alt.Tooltip("Flow:N", title=""),
    ]
    if not hidden:
        tips.append(alt.Tooltip("Dollars:Q", format="$,.2f", title="Amount"))
    return (
        alt.Chart(long)
        .mark_bar(cornerRadiusTopLeft=5, cornerRadiusTopRight=5)
        .encode(
            x=alt.X(
                "yearmonth(Month):O",
                axis=alt.Axis(format="%b", labelAngle=0, title=None),
            ),
            y=alt.Y("Dollars:Q", stack=None, axis=y_axis),
            color=alt.Color(
                "Flow:N",
                scale=alt.Scale(domain=["In", "Out"], range=[GREEN, RED]),
                legend=alt.Legend(title=None, orient="top", direction="horizontal", labelColor=INK),
            ),
            xOffset="Flow:N",
            tooltip=tips,
        )
        .properties(height=280)
        .configure(background="transparent")
        .configure_view(strokeWidth=0)
        .configure_axis(
            labelColor=MUTED,
            tickColor="#243044",
            domainColor="#243044",
            gridColor="#1A2330",
            labelFont="Outfit, sans-serif",
        )
        .configure_legend(labelColor=INK, labelFont="Outfit, sans-serif")
    )


def is_retirement(account):
    return "justworks" in str(account).lower()


def is_transfer(description):
    text = str(description).lower()
    return any(marker in text for marker in ("transfer", "payment thank you", "ccpymt", "rocket mortgage"))


def activity_log(tx):
    if tx.empty:
        return tx
    return tx[~tx.Account.map(is_retirement)]


def real_spending(tx):
    if tx.empty:
        return tx
    kept = tx[~tx.Account.map(is_retirement) & ~tx.Description.map(is_transfer)]
    return kept


RANGES = {"Day": 1, "Week": 7, "Month": 30, "Quarter": 90}


def net_worth_times(span, tx):
    now = pd.Timestamp.now()
    start = now - pd.Timedelta(days=RANGES[span])
    times = {start, now}
    if span != "Day":
        days = pd.date_range(now.normalize() - pd.Timedelta(days=RANGES[span] - 1), now.normalize(), freq="D")
        times.update(min(day + pd.Timedelta(hours=23, minutes=59), now) for day in days)
    if not tx.empty:
        posted = pd.to_datetime(tx.loc[~tx.Pending, "Date"])
        posted = posted[(posted >= start) & (posted <= now)]
        times.update(posted.tolist())
    return pd.DatetimeIndex(sorted(times))


def net_worth_series(accts, tx, span):
    when = net_worth_times(span, tx)
    total = pd.Series(0.0, index=when)
    posted = tx.loc[~tx.Pending] if not tx.empty else tx
    for row in accts.itertuples(index=False):
        current = float(row.Balance)
        if posted.empty:
            total += current
            continue
        mine = posted[(posted.Institution == row.Institution) & (posted.Account == row.Account)]
        if mine.empty:
            total += current
            continue
        order = np.argsort(pd.to_datetime(mine.Date).to_numpy())
        dates = pd.to_datetime(mine.Date).to_numpy()[order]
        amounts = mine.Amount.to_numpy()[order]
        suffix = np.cumsum(amounts[::-1])[::-1]
        idx = np.searchsorted(dates, when.to_numpy(), side="right")
        future = np.zeros(len(when))
        in_range = idx < len(amounts)
        future[in_range] = suffix[idx[in_range]]
        total += current - future
    total.name = "Worth"
    return total


def net_worth_chart(series, span, label="Net worth"):
    frame = series.rename_axis("When").reset_index()
    low = float(series.min())
    high = float(series.max())
    pad = max((high - low) * 0.2, 1.0)
    tick = {"Day": "%I %p", "Week": "%a", "Month": "%b %d", "Quarter": "%b %d"}[span]
    base = alt.Chart(frame).encode(
        x=alt.X("When:T", axis=alt.Axis(format=tick, labelAngle=0, title=None, tickCount=7)),
        y=alt.Y(
            "Worth:Q",
            scale=alt.Scale(domain=[low - pad, high + pad], zero=False, clamp=True),
            axis=alt.Axis(format="$,.0f", title=None),
        ),
        tooltip=[
            alt.Tooltip("When:T", title="", format="%b %d, %I:%M %p"),
            alt.Tooltip("Worth:Q", title=label, format="$,.2f"),
        ],
    )
    line = base.mark_line(color=BLUE, strokeWidth=2.6, interpolate="linear")
    return (
        line
        .properties(height=260)
        .configure(background="transparent")
        .configure_view(strokeWidth=0)
        .configure_axis(
            labelColor=MUTED,
            tickColor="#243044",
            domainColor="#243044",
            gridColor="#1A2330",
            labelFont="Outfit, sans-serif",
        )
    )


def spending_list(tx):
    recent = real_spending(tx)
    recent = recent[(recent.Date > datetime.now() - pd.Timedelta(days=30)) & (recent.Amount < 0)]
    if recent.empty:
        return None
    recent = recent.copy()
    recent["Description"] = recent["Description"].map(redact_account_numbers)
    top = recent.groupby("Description", as_index=False).Amount.sum()
    top["Spent"] = -top.Amount
    top = top.nlargest(8, "Spent")
    widest = float(top.Spent.max()) or 1.0
    rows = []
    for row in top.to_dict("records"):
        label = clean_label(row["Description"]) or "Untitled"
        width = max(4.0, row["Spent"] / widest * 100)
        rows.append(
            "<div class='spend'>"
            f"<div class='spend-label' title='{html.escape(label)}'>{html.escape(label)}</div>"
            f"<div class='spend-track'><div class='spend-fill' style='width:{width:.1f}%'></div></div>"
            f"<div class='spend-amt'>{money(row['Spent'])}</div>"
            "</div>"
        )
    return "".join(rows)


def paint_amount(value):
    align = "text-align: right; font-variant-numeric: tabular-nums; font-weight: 600;"
    if value > 0:
        return f"color: {GREEN}; {align}"
    if value < 0:
        return f"color: {RED}; {align}"
    return align


def paint_pending(value):
    if value == "Pending":
        return f"color: {BLUE}; font-weight: 600"
    return f"color: {MUTED}"


def transaction_show(view):
    show = view.loc[:, ["Date", "Description", "Amount", "Account", "Institution", "Pending"]].copy()
    show["Description"] = show["Description"].map(redact_account_numbers)
    show["Account"] = show["Account"].map(asset_label)
    show["Institution"] = show["Institution"].map(title_caps)
    show["Pending"] = show["Pending"].map(lambda pending: "Pending" if pending else "Posted")
    return show


def style_transactions(view):
    show = transaction_show(view)
    return (
        show.style.format({"Date": "{:%b %d, %Y}", "Amount": money}, na_rep="")
        .map(paint_amount, subset=["Amount"])
        .map(paint_pending, subset=["Pending"])
    )


def html_table(show, height=460):
    money_cols = {"Amount", "Market value", "Cost basis", "Purchase price", "Balance", "Available"}
    head = "".join(f"<th>{html.escape(str(col))}</th>" for col in show.columns)
    body = []
    for rec in show.itertuples(index=False):
        cells = []
        for col, value in zip(show.columns, rec):
            if pd.isna(value):
                text, cls = "", ""
            elif col in money_cols and isinstance(value, (int, float)):
                text = html.escape(money(float(value)))
                cls = " class='money'"
            elif hasattr(value, "strftime"):
                text = html.escape(f"{value:%b %d, %Y}")
                cls = ""
            else:
                text = html.escape(str(value))
                cls = ""
            cells.append(f"<td{cls}>{text}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    st.markdown(
        (
            f"<div class='sheet' style='max-height:{height}px'>"
            f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"
            "</div>"
        ),
        unsafe_allow_html=True,
    )


def filled_columns(frame, always=()):
    keep = []
    for col in frame.columns:
        if col in always:
            keep.append(col)
            continue
        filled = frame[col].astype(str).str.strip().str.lower()
        if (~filled.isin(["", "none", "nat", "nan"])).any():
            keep.append(col)
    return keep


def find_account(data, account_id):
    for index, account in enumerate(data.get("accounts") or []):
        if account_identity(account, index) == str(account_id):
            return account
    return None


def connection_for(account, data):
    org = account.get("org") if isinstance(account.get("org"), dict) else {}
    conn_id = str(account.get("conn_id") or "")
    for conn in data.get("connections") or []:
        if str(conn.get("conn_id") or "") == conn_id:
            return org, conn
    return org, {}


def labelize(key):
    return str(key).replace("_", " ").replace("-", " ").capitalize()


def display_value(key, value):
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        looks_like_time = "date" in str(key) or "time" in str(key) or 1_000_000_000 < value < 4_000_000_000
        if looks_like_time:
            try:
                return datetime.fromtimestamp(value).strftime("%b %d, %Y")
            except (OverflowError, OSError, ValueError):
                pass
    if isinstance(value, dict):
        parts = [f"{labelize(k)}: {display_value(k, v)}" for k, v in value.items() if v not in (None, "")]
        return ", ".join(parts)
    return clean_label(value)


def detail_facts(account, data):
    org, conn = connection_for(account, data)
    facts = []
    currency = account.get("currency") or "USD"
    if currency:
        facts.append(("Currency", currency if not str(currency).startswith("http") else "Custom"))
    if account.get("id"):
        facts.append(("Account id", str(account["id"])))
    website = org.get("domain") or org.get("url") or conn.get("org_url") or ""
    if website:
        facts.append(("Website", website if str(website).startswith("http") else f"https://{website}"))
    connection_name = conn.get("name") or account.get("conn_name")
    if connection_name and connection_name != institution_name(account, data.get("connections")):
        facts.append(("Connection", clean_label(connection_name)))
    extra = account.get("extra") if isinstance(account.get("extra"), dict) else {}
    for key, value in extra.items():
        if value in (None, "", [], {}):
            continue
        facts.append((labelize(key), display_value(key, value)))
    return facts


def holdings_frame(account):
    rows = []
    for holding in account.get("holdings") or []:
        def num(key):
            raw = holding.get(key)
            if raw in (None, ""):
                return None
            return float(raw)
        rows.append({
            "Symbol": clean_label(holding.get("symbol") or ""),
            "Description": clean_label(holding.get("description") or ""),
            "Shares": num("shares"),
            "Market value": num("market-value"),
            "Cost basis": num("cost-basis"),
            "Purchase price": num("purchase-price"),
            "Currency": holding.get("currency") or "",
        })
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    return frame[filled_columns(frame)]


def transaction_frame(account):
    rows = []
    for txn in account.get("transactions") or []:
        posted = int(txn.get("posted") or 0)
        happened = int(txn.get("transacted_at") or 0)
        when = posted or happened
        row = {
            "Date": datetime.fromtimestamp(when) if when else pd.NaT,
            "Description": clean_label(txn.get("description") or ""),
            "Amount": float(txn.get("amount") or 0),
            "Pending": "Pending" if txn.get("pending") or not posted else "Posted",
        }
        if happened and posted and abs(happened - posted) > 3600:
            row["Purchased"] = datetime.fromtimestamp(happened)
        extra = txn.get("extra") if isinstance(txn.get("extra"), dict) else {}
        for key in ("payee", "memo", "category"):
            if txn.get(key):
                extra.setdefault(key, txn.get(key))
        for key, value in extra.items():
            if isinstance(value, (dict, list)):
                value = json.dumps(value)
            if value in (None, ""):
                continue
            row[labelize(key)] = clean_label(value)
        if txn.get("id"):
            row["Id"] = str(txn["id"])
        rows.append(row)
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame = frame.sort_values("Date", ascending=False)
    return frame[filled_columns(frame, always={"Date", "Description", "Amount", "Pending"})]


def is_credit_card(institution, account, account_id=""):
    if str(account_id) in {"manual-mortgage", "manual-house"}:
        return False
    text = f"{institution} {account}".lower()
    if "mortgage" in text:
        return False
    if any(word in text for word in ("credit card", "visa", "mastercard")):
        return True
    return "card" in text and "savings" not in text and "debit" not in text


def with_pending_cards(accts, tx):
    """Add pending purchases to the card balance. Pending payments stay on the bank side until they post."""
    if accts.empty:
        return accts
    frame = accts.copy()
    frame["PendingAmount"] = 0.0
    if tx.empty or "Pending" not in tx.columns:
        return frame
    charges = tx.loc[tx.Pending.fillna(False) & (tx.Amount < 0)]
    pending = (
        charges.groupby(["Institution", "Account"], as_index=False)["Amount"]
        .sum()
        .rename(columns={"Amount": "PendingAmount"})
    )
    frame = frame.drop(columns=["PendingAmount"]).merge(pending, on=["Institution", "Account"], how="left")
    frame["PendingAmount"] = frame["PendingAmount"].fillna(0.0)
    for idx, row in frame.iterrows():
        if is_credit_card(row.Institution, row.Account, row.Id) and row.PendingAmount:
            frame.at[idx, "Balance"] = float(row.Balance) + float(row.PendingAmount)
    return frame


def credit_left(row):
    if not is_credit_card(row.get("Institution"), row.get("Account"), row.get("Id")):
        return None
    available = row.get("Available")
    if available is None or pd.isna(available):
        return None
    available = float(available)
    if available == 0:
        return None
    # Wells reports the credit still left as a negative number.
    return abs(available)


def is_debt_account(institution, account, account_id, balance):
    if str(account_id) == "manual-mortgage":
        return True
    if str(account_id) == "manual-house":
        return False
    text = f"{institution} {account}".lower()
    if any(word in text for word in ("mortgage", "credit card", "visa", "mastercard")):
        return True
    if "card" in text and "savings" not in text and "debit" not in text:
        return True
    if any(word in text for word in ("checking", "savings", "retirement", "401", "brokerage", "house")):
        return False
    return float(balance) < 0


def mark_debts(accts):
    tagged = accts.copy()
    tagged["Debt"] = [
        is_debt_account(row.Institution, row.Account, row.Id, row.Balance)
        for row in tagged.itertuples(index=False)
    ]
    return tagged


LOGOS = {
    'amex': '<svg viewBox="0 0 998 998" xmlns="http://www.w3.org/2000/svg"><g transform="translate(-55.5,-1002.3452)"><path fill="#016fd0" d="m 55.5,1002.3454 997.5168,0 0,538.4893 -49.3744,77.1475 49.3744,68.6613 0,313.2187 -997.5168,0 0,-507.6304 L 86.358989,1456.744 55.5,1422.7991 Z"/><path fill="#ffffff" d="m 249.14015,1697.4441 0,-156.6094 165.82027,0 17.79072,23.1924 18.37901,-23.1924 601.88665,0 0,145.8088 c 0,0 -15.7404,10.644 -33.9449,10.8006 l -333.27706,0 -20.05834,-24.6872 0,24.6872 -65.72965,0 0,-42.1418 c 0,0 -8.97877,5.8825 -28.39026,5.8825 l -22.37277,0 0,36.2593 -99.52024,0 -17.7653,-23.6898 -18.03807,23.6898 z"/><path fill="#ffffff" d="m 55.5,1422.7991 37.393125,-87.1766 64.667505,0 21.22103,48.8328 0,-48.8328 80.38767,0 12.63289,35.2949 12.24716,-35.2949 360.8573,0 0,17.7439 c 0,0 18.96995,-17.7439 50.14586,-17.7439 l 117.08499,0.4092 20.85469,48.1937 0,-48.6029 67.27259,0 18.5154,27.6834 0,-27.6834 67.88977,0 0,156.6093 -67.88977,0 -17.74392,-27.7731 0,27.7731 -98.83835,0 -9.93959,-24.6872 -26.57108,0 -9.77781,24.6872 -67.02872,0 c -26.82589,0 -43.97406,-17.3816 -43.97406,-17.3816 l 0,17.3816 -101.06318,0 -20.05835,-24.6872 0,24.6872 -375.80462,0 -9.93274,-24.6872 -26.48635,0 -9.86254,24.6872 -46.1989,0 z"/><path fill="#016fd0" d="m 106.12803,1354.9291 -50.435161,117.2641 32.835892,0 9.305914,-23.4816 54.099665,0 9.2577,23.4816 33.55915,0 -50.38695,-117.2641 -38.23621,0 z m 18.66004,27.2909 16.49028,41.0329 -33.02877,0 16.53849,-41.0329 z"/><path fill="#016fd0" d="m 198.22282,1472.1735 0,-117.2642 46.66163,0.1733 27.13999,75.6045 26.4901,-75.7778 46.28848,0 0,117.2642 -29.31604,0 0,-86.4052 -31.07562,86.4052 -25.71023,0 -31.16227,-86.4052 0,86.4052 z"/><path fill="#016fd0" d="m 364.86136,1472.1735 0,-117.2642 95.66287,0 0,26.2302 -66.03824,0 0,20.0583 64.49529,0 0,24.6872 -64.49529,0 0,20.8298 66.03824,0 0,25.4587 z"/><path fill="#016fd0" d="m 477.49667,1354.9291 0,117.2641 29.31604,0 0,-41.6596 12.34359,0 35.15032,41.6596 35.82536,0 -38.57374,-43.2025 c 15.8309,-1.3359 32.16085,-14.9233 32.16085,-36.0182 0,-24.6765 -19.36827,-38.0434 -40.98459,-38.0434 l -65.23783,0 z m 29.31604,26.2301 33.51093,0 c 8.03881,0 13.88655,6.2882 13.88655,12.3436 0,7.7905 -7.57673,12.3436 -13.45259,12.3436 l -33.94489,0 0,-24.6872 z"/><path fill="#016fd0" d="m 625.61982,1472.1735 -29.93322,0 0,-117.2642 29.93322,0 z"/><path fill="#016fd0" d="m 696.59549,1472.1735 -6.4611,0 c -31.26172,0 -50.24229,-24.6292 -50.24229,-58.1499 0,-34.3488 18.76806,-59.1143 58.24634,-59.1143 l 32.40194,0 0,27.7731 -33.58657,0 c -16.026,0 -27.35994,12.5067 -27.35994,31.6305 0,22.7096 12.95987,32.2476 31.63047,32.2476 l 7.71474,0 z"/><path fill="#016fd0" d="m 760.3868,1354.9291 -50.43515,117.2641 32.83589,0 9.30591,-23.4816 54.09967,0 9.25769,23.4816 33.55915,0 -50.38694,-117.2641 -38.23622,0 z m 18.66005,27.2909 16.49027,41.0329 -33.02876,0 16.53849,-41.0329 z"/><path fill="#016fd0" d="m 852.43338,1472.1735 0,-117.2642 37.27187,0 47.59035,73.6759 0,-73.6759 29.31604,0 0,117.2642 -36.06644,0 -48.79578,-75.6045 0,75.6045 z"/><path fill="#016fd0" d="m 269.1985,1677.3858 0,-117.2642 95.66286,0 0,26.2302 -66.03823,0 0,20.0583 64.49528,0 0,24.6872 -64.49528,0 0,20.8298 66.03823,0 0,25.4587 z"/><path fill="#016fd0" d="m 737.94653,1677.3858 0,-117.2642 95.66287,0 0,26.2302 -66.03824,0 0,20.0583 64.1867,0 0,24.6872 -64.1867,0 0,20.8298 66.03824,0 0,25.4587 z"/><path fill="#016fd0" d="m 368.57408,1677.3858 46.57779,-57.9089 -47.68678,-59.3553 36.93435,0 28.39991,36.6932 28.49635,-36.6932 35.48784,0 -47.05996,58.6321 46.66353,58.6321 -36.92851,0 -27.57537,-36.1148 -26.90518,36.1148 z"/><path fill="#016fd0" d="m 499.86944,1560.1414 0,117.2641 30.08751,0 0,-37.0308 30.85899,0 c 26.11107,0 45.90274,-13.8524 45.90274,-40.7917 0,-22.3164 -15.52271,-39.4416 -42.09358,-39.4416 l -64.75566,0 z m 30.08751,26.5194 32.49837,0 c 8.43546,0 14.46515,5.1701 14.46515,13.5008 0,7.8262 -5.99925,13.5008 -14.56158,13.5008 l -32.40194,0 0,-27.0016 z"/><path fill="#016fd0" d="m 619.44802,1560.1216 0,117.2642 29.31604,0 0,-41.6597 12.34359,0 35.15032,41.6597 35.82536,0 -38.57374,-43.2026 c 15.83089,-1.3361 32.16085,-14.9233 32.16085,-36.0183 0,-24.6764 -19.36827,-38.0433 -40.98459,-38.0433 l -65.23783,0 z m 29.31604,26.2302 33.51093,0 c 8.03881,0 13.88654,6.2881 13.88654,12.3435 0,7.7906 -7.57673,12.3436 -13.45259,12.3436 l -33.94488,0 0,-24.6871 z"/><path fill="#016fd0" d="m 847.18735,1677.3858 0,-25.4587 58.67066,0 c 8.68115,0 12.44003,-4.6912 12.44003,-9.8363 0,-4.9296 -3.74703,-9.9134 -12.44003,-9.9134 l -26.5126,0 c -23.04571,0 -35.88042,-14.0409 -35.88042,-35.1214 0,-18.8023 11.75348,-36.9344 45.99918,-36.9344 l 57.08913,0 -12.3436,26.3844 -49.37438,0 c -9.43821,0 -12.3436,4.9526 -12.3436,9.6821 0,4.8612 3.59036,10.222 10.80065,10.222 l 27.77309,0 c 25.69029,0 36.83792,14.5724 36.83792,33.6556 0,20.5163 -12.42212,37.3201 -38.23646,37.3201 z"/><path fill="#016fd0" d="m 954.78398,1677.3858 0,-25.4587 58.67062,0 c 8.6812,0 12.4401,-4.6912 12.4401,-9.8363 0,-4.9296 -3.7471,-9.9134 -12.4401,-9.9134 l -26.51256,0 c -23.04571,0 -35.88043,-14.0409 -35.88043,-35.1214 0,-18.8023 11.75348,-36.9344 45.99918,-36.9344 l 57.08911,0 -12.3436,26.3844 -49.37436,0 c -9.4382,0 -12.34359,4.9526 -12.34359,9.6821 0,4.8612 3.59035,10.222 10.80064,10.222 l 27.77311,0 c 25.6903,0 36.8379,14.5724 36.8379,33.6556 0,20.5163 -12.4221,37.3201 -38.2365,37.3201 z"/></g></svg>',
    'bofa': '<svg viewBox="590 0 130 73" xmlns="http://www.w3.org/2000/svg"><path fill="#E31837" d="M653.3 72.1c21-18 50.5-35.5 66.7-41.8-2.5-1.6-6.4-3.9-10.8-6.4-20.9 6.9-45.3 22.2-67.1 39.5 3.7 2.8 7.6 5.7 11.2 8.7z"/><path fill="#012169" d="M643.7 23.2c-3.1-1.5-6.5-2.9-9.1-4.1-7.9 3.9-18.2 9.8-31.2 19.1 2.8 1.5 5.8 3.3 9 5.1 10-7.4 20.1-14.4 31.3-20.1z"/><path fill="#E31837" d="M662.4 14.6c-3.8-2.1-17-7-26.1-9.1-2.7 1-6.5 2.5-9.1 3.6 3.3.9 15.6 4.2 26.1 9.5 2.7-1.3 6.5-2.9 9.1-4z"/><path fill="#012169" d="M617.7 13.3c-11.7 5.4-24 12.8-30.7 17.1 2.4 1.1 4.8 2 8.1 3.6 14.8-10 26.4-16.1 31-18.1-3.3-1.2-6.4-2-8.4-2.6z"/><path fill="#E31837" d="M671.2 11.5c2.7-.9 5.8-1.7 8.5-2.5-7.8-3.3-17.6-6.8-26.4-9-1.4.4-5.6 1.5-8.5 2.4 3 .9 12.9 3.2 26.4 9.1zm-49.3 37.6c3.2 1.9 6.6 4.5 9.9 6.7 21.9-17 43.5-30.1 67.2-37.5-3.3-1.7-6.2-3.2-9.9-5-14.2 3.6-38.5 13.3-67.2 35.8z"/></svg>',
    'chase': '<svg viewBox="0 0 25 24" fill="#3D96E8" xmlns="http://www.w3.org/2000/svg"><path d="M0.497 15.416c0 0.468 0.38 0.85 0.848 0.85h5.939V0.572L0.497 7.719v7.697m15.42 8.584c0.467 0 0.846-0.38 0.846-0.849v-5.939H1.07l7.148 6.787h7.699M24.503 8.586a0.844 0.844 0 0 0-0.847-0.846h-5.94V23.433l6.784-7.15L24.503 8.585M9.084 0a0.847 0.847 0 0 0-0.847 0.847v5.942h15.692L16.783 0H9.084Z"/></svg>',
    'wells': '<svg viewBox="0 0 79.375 79.375" xmlns="http://www.w3.org/2000/svg"><g transform="translate(25.4942 -110.859)"><g transform="matrix(.990763 0 0 -.990763 -69.4197 851.617)"><path d="m44.335 667.549h80.115v80.115h-80.115z" fill="#dd1e25"/><path d="m113.38 698.373c0 3.219-1.328 5.093-3.783 5.093-2.456 0-3.783-1.874-3.783-5.093 0-3.238 1.309-5.093 3.783-5.093 2.473 0 3.783 1.855 3.783 5.093m2.983 0c0-3.965-2.819-6.748-6.766-6.748-3.929 0-6.766 2.783-6.766 6.748 0 3.947 2.855 6.748 6.766 6.748 3.928 0 6.766-2.801 6.766-6.748m-20.445-.5819c0-.3631.055-.6001.2-.8911h2.165v-3.219c-.709-.292-1.419-.419-2.146-.419-2.62 0-3.984 1.873-3.984 5.111s1.364 5.111 3.838 5.111c1.655 0 2.619-.819 3.183-2.237l.2-.509h1.31v3.255c-1.637.782-3.11 1.128-4.82 1.128-4.002 0-6.693-2.674-6.693-6.766 0-4.111 2.619-6.73 6.693-6.73 1.618 0 3.292.455 5.092 1.346v5.675h-4.838c-.145-.291-.2-.51-.2-.8549m-11.059 3.31c0 1.328-.819 2.0369-2.456 2.0369h-2.146v-4.092h2.146c1.619 0 2.456.746 2.456 2.0551m-14.242-3.7101-1.783 4.82-1.782-4.82zm17.77-3.965c.11-.1999.164-.4369.164-.746 0-.309-.054-.546-.164-.746-.4-.054-.909-.09-1.418-.09-1.764 0-2.619.727-2.82 2.419l-.072.636c-.218 1.837-.819 2.546-2.819 2.546h-1.001v-3.874h1.728v-1.5819h-11.441v1.5819h1.492l-.837 2.274h-4.729l-.837-2.274h1.528v-1.5819h-4.82v1.5819h1.273l4.456 11.15h2.419l4.548-11.15h2.51v9.567h-1.546v1.583h7.312c2.601 0 4.292-1.2919 4.292-3.365 0-2.055-1.691-3.147-3.328-3.22v-.054c1.655-.127 2.328-1.055 2.492-2.492l.072-.673c.109-1.055.328-1.528 1.164-1.528.146 0 .273.019.382.037m-27.72 9.712c1.218 0 1.637-.527 2.037-2.055l.127-.491h1.31v4.129h-10.967v-1.583h1.546v-9.567h-1.546v-1.5819h6.074v1.5819h-1.819v3.711h3.747c.146.309.2.545.2.909 0 .346-.054.564-.2.873h-3.747v4.074zm55.26 11.697c0 2.001-1.219 3.383-3.511 3.91l-2.31.528c-1.346.309-1.909.837-1.909 1.727 0 1.074.855 1.747 2.528 1.747s2.655-.601 3.037-2.019l.164-.618h1.309v3.146c-1.473.7461-3.037 1.127-4.62 1.127-3.11 0-5.11-1.491-5.11-3.891 0-1.856 1.163-3.22 3.401-3.711l2.31-.509c1.473-.328 2.019-.91 2.019-1.874 0-1.182-.892-1.837-2.674-1.837-2.019 0-3.056.801-3.51 2.328l-.237.783h-1.309v-3.566c1.655-.818 3.237-1.1819 5.365-1.1819 3.056 0 5.057 1.5279 5.057 3.9109m-11.642.8h-1.309l-.146-.637c-.364-1.618-.873-2.127-2.073-2.127h-2.528v9.5661h1.728v1.5829h-5.985v-1.5829h1.547v-9.5661h-1.547v-1.583h10.313zm-11.459 0h-1.31l-.145-.637c-.364-1.618-.873-2.127-2.073-2.127h-2.529v9.5661h1.728v1.5829h-5.984v-1.5829h1.546v-9.5661h-1.546v-1.583h10.313zm-37.015-4.347-3.202 11.1491h-1.455v1.5829h5.93v-1.5829h-1.71l2.128-7.6751 2.546 9.258h2.62l2.6-9.276 2.092 7.6931h-1.782v1.5829h15.425v-4.129h-1.31l-.127.491c-.401 1.528-.819 2.0551-2.037 2.0551h-3.019v-3.8371h3.656c.145-.309.199-.528.199-.873 0-.364-.054-.5999-.199-.91h-3.656v-3.946h3.146c1.182 0 1.71.509 2.074 2.127l.145.637h1.31v-4.347h-10.931v1.583h1.546v9.5661h-2.512l-3.183-11.1491h-2.528l-2.583 9.239-2.655-9.239z" fill="#FFCD41"/></g></g></svg>',
    'rocket': '<svg viewBox="0 0 270 276" fill="#DE3341" xmlns="http://www.w3.org/2000/svg"><path d="m 264.58609,132.31442 c 0,48.23648 -25.82037,90.42907 -64.38153,113.55437 -1.47537,0.87936 -3.36192,0.59522 -4.53928,-0.65298 l -44.39177,-47.25702 c -1.83034,-1.94354 -1.03568,-5.12219 1.48922,-5.98692 24.78547,-8.49873 42.60455,-31.9921 42.60455,-59.65745 0,-35.183848 -28.81422,-63.629076 -64.12589,-63.047478 C 96.667401,69.848616 69.271714,98.776109 69.271714,133.3501 v 108.92884 c 0,2.87989 -3.149544,4.62553 -5.618081,3.12167 C 25.929949,222.47398 0.60593525,181.21774 0.01007683,134.00307 -0.88371077,61.378913 57.794305,1.0551994 130.41823,0.04791095 204.34727,-0.97356209 264.58609,58.640792 264.58609,132.32905 Z m 370.82334,95.50813 c -5.68893,1.31905 -18.10245,1.30519 -18.10245,-13.77569 v -38.20618 h 18.48592 c 0.93634,0 1.70252,-0.76617 1.70252,-1.70252 V 160.6751 c 0,-0.93635 -0.76618,-1.70252 -1.70252,-1.70252 h -18.48592 v -24.20333 c 0,-1.33368 -1.4615,-2.14221 -2.59651,-1.44765 l -18.34424,11.43483 c -0.49589,0.31263 -0.79389,0.85165 -0.79389,1.44764 v 12.76851 h -11.80367 c -0.93634,0 -1.70252,0.76617 -1.70252,1.70252 v 13.46306 c 0,0.93635 0.76618,1.70252 1.70252,1.70252 h 11.77518 v 39.78087 c 0,26.34554 22.33064,30.77162 30.94179,30.77162 4.04339,0 7.12193,-0.83701 9.68996,-1.40452 0.7808,-0.17017 1.33368,-0.8655 1.33368,-1.6594 v -13.86116 c 0,-1.10652 -1.02182,-1.90119 -2.09985,-1.64554 z m 175.4649,-35.3263 v 50.57736 c 0,0.93634 -0.76232,1.70252 -1.70174,1.70252 h -15.16174 c -0.93942,0 -1.70945,-0.75232 -1.70945,-1.68866 v -8.22846 h -0.60831 c -3.00309,3.6322 -11.30393,11.54879 -26.37172,11.54879 -8.47024,0 -16.25901,-2.68121 -21.90481,-7.56161 -5.57573,-4.7957 -8.64042,-11.27929 -8.64042,-18.2449 0,-8.41326 4.07188,-15.5352 11.77518,-20.58577 7.53389,-4.93661 17.99002,-7.54776 30.23414,-7.54776 h 13.76029 v -1.46073 c 0,-9.77543 -6.16017,-15.86168 -16.04725,-15.86168 -10.66712,0 -13.95819,6.62604 -14.89454,9.68995 -0.28414,0.90786 -1.13501,1.51849 -2.08599,1.51849 h -16.25824 c -1.36217,0 -2.39785,-1.23435 -2.15606,-2.56803 0.72305,-3.87321 3.0077,-11.42096 10.08651,-17.59192 6.52671,-5.68969 15.33653,-8.68277 25.47772,-8.68277 21.99183,0 36.19103,13.73335 36.19103,34.99981 z m -20.32858,14.24387 h -13.57548 c -13.98976,0 -21.70769,4.38373 -21.70769,12.34268 0,6.68225 5.27773,10.66943 14.11527,10.66943 12.07394,0 21.1679,-7.43457 21.1679,-17.80522 z M 418.60204,133.15143 h -16.34372 c -0.63835,0 -1.23434,0.36884 -1.51848,0.93635 l -41.38329,82.28531 -41.38406,-82.28531 c -0.28414,-0.56751 -0.88014,-0.93635 -1.51849,-0.93635 h -17.39325 c -0.93635,0 -1.70252,0.76617 -1.70252,1.70252 v 108.23352 c 0,0.93634 0.76617,1.70252 1.70252,1.70252 h 17.4641 c 0.93634,0 1.70251,-0.76618 1.70251,-1.70252 v -66.87795 l 34.04961,67.47394 c 0.28336,0.56751 0.87936,0.93635 1.51771,0.93635 h 9.59062 c 0.63835,0 1.23435,-0.35421 1.51772,-0.93635 l 34.54626,-68.2686 v 67.65875 c 0,0.93634 0.76617,1.70252 1.70252,1.70252 h 17.4641 c 0.93635,0 1.70252,-0.76618 1.70252,-1.70252 V 134.84009 c 0,-0.93635 -0.76617,-1.70252 -1.70252,-1.70252 z m 308.49929,27.52367 v 78.12796 c 0,11.13683 -3.87321,20.52879 -11.19381,27.12634 -7.3206,6.61064 -17.74823,10.10115 -30.1479,10.10115 -28.70026,0 -37.69488,-18.78392 -39.96491,-25.35298 -0.38347,-1.09189 0.45355,-2.24153 1.61705,-2.24153 h 17.29392 c 0.62449,0 1.192,0.32649 1.48999,0.88013 1.29133,2.4402 6.04391,9.12246 19.20974,9.12246 13.16507,0 21.35117,-7.46306 21.35117,-19.47925 v -8.02979 h -0.0708 c -2.36936,3.09241 -11.26465,11.009 -24.43049,11.009 -22.41534,0 -40.64561,-18.93946 -40.64561,-42.23493 0,-11.47718 4.28441,-22.16046 12.05855,-30.10555 7.66095,-7.81649 17.80522,-12.12939 28.5732,-12.12939 13.12272,0 22.40148,7.29211 25.6502,11.3355 h 0.596 v -8.15762 c 0,-0.93634 0.76617,-1.70251 1.70252,-1.70251 h 15.19407 c 0.93635,0 1.70252,0.76617 1.70252,1.70251 z m -20.33012,39.04242 c 0,-13.81804 -9.84627,-24.64301 -22.40148,-24.64301 -12.55597,0 -22.57242,10.82497 -22.57242,24.64301 0,13.81881 9.91711,24.64301 22.57242,24.64301 12.65454,0 22.40148,-11.05135 22.40148,-24.64301 z M 903.54648,160.6751 v 78.12796 c 0,11.13683 -3.87321,20.52879 -11.19612,27.12634 -7.31521,6.61064 -17.74901,10.10115 -30.14636,10.10115 -28.69872,0 -37.69258,-18.78392 -39.96414,-25.35298 -0.38501,-1.09189 0.45431,-2.24153 1.61704,-2.24153 h 17.2947 c 0.62372,0 1.19353,0.32649 1.48614,0.88013 1.29364,2.4402 6.04467,9.12246 19.21205,9.12246 13.16737,0 21.35271,-7.46306 21.35271,-19.47925 v -8.02979 h -0.0693 c -2.37167,3.09241 -11.26543,11.009 -24.4328,11.009 -22.41534,0 -40.64176,-18.93946 -40.64176,-42.23493 0,-11.47718 4.28132,-22.16046 12.05854,-30.10555 7.65402,-7.81649 17.80291,-12.12939 28.56782,-12.12939 13.12117,0 22.39994,7.29211 25.64943,11.3355 h 0.60062 v -8.15762 c 0,-0.93634 0.76232,-1.70251 1.70175,-1.70251 h 15.19253 c 0.93943,0 1.70175,0.76617 1.70175,1.70251 z m -20.34398,39.04242 c 0,-13.81804 -9.84858,-24.64301 -22.39994,-24.64301 -12.55906,0 -22.57705,10.82497 -22.57705,24.64301 0,13.81881 9.91789,24.64301 22.57705,24.64301 12.65146,0 22.39994,-11.05135 22.39994,-24.64301 z m -366.69525,2.22767 c 0,24.54368 -19.9043,44.44798 -44.44875,44.44798 -24.54368,0 -44.44797,-19.9043 -44.44797,-44.44798 0,-24.54368 19.90429,-44.44875 44.44797,-44.44875 24.54445,0 44.44875,19.90507 44.44875,44.44875 z m -19.46461,0 c 0,-13.79032 -11.17995,-24.9695 -24.96951,-24.9695 -13.79032,0 -24.9695,11.17918 -24.9695,24.9695 0,13.78956 11.17918,24.96951 24.9695,24.96951 13.78956,0 24.96951,-11.17995 24.96951,-24.96951 z m 76.59639,-43.95208 c -1.36217,-0.22639 -3.66068,-0.49667 -6.54056,-0.49667 -10.81034,0 -19.0388,7.06573 -22.33064,11.39248 h -0.596 v -8.19996 c 0,-0.93635 -0.76617,-1.70252 -1.70252,-1.70252 h -15.15172 c -0.93635,0 -1.70252,0.75231 -1.70252,1.68866 v 82.39851 c 0,0.93634 0.76617,1.70252 1.70252,1.70252 h 17.09603 c 0.93635,0 1.70175,-0.76618 1.70175,-1.70252 v -46.68952 c 0,-12.89632 7.84575,-20.91225 20.45794,-20.91225 2.52567,0 4.56854,0.1848 6.03004,0.36884 1.30519,0.17017 2.45406,-0.85088 2.45406,-2.17069 v -14.00285 c 0,-0.83702 -0.59599,-1.54621 -1.41838,-1.67403 z m 426.09862,46.43463 c -0.2464,1.90119 -0.60064,3.54673 -0.93945,4.8804 -0.20021,0.75231 -0.86243,1.26284 -1.64785,1.26284 H 932.2606 c 1.12423,4.24205 5.94457,18.18792 24.00158,18.18792 8.70125,0 15.32344,-3.7169 18.38813,-7.19278 0.38501,-0.42582 0.92402,-0.68147 1.49384,-0.68147 h 17.80291 c 1.27823,0 2.11756,1.34831 1.51694,2.48332 -3.88861,7.41994 -11.06521,14.81138 -21.1833,19.3368 -5.47486,2.45406 -11.47333,3.70303 -17.84141,3.70303 -8.28544,0 -15.99336,-1.98665 -22.88506,-5.87373 -11.77363,-6.6399 -22.56164,-19.69177 -22.56164,-38.58888 0.0308,-3.61756 0.53902,-15.18021 8.61655,-26.11837 1.09343,-1.47536 5.78286,-7.6186 14.0991,-12.37118 6.9071,-3.94405 14.48411,-5.9592 22.53084,-5.9592 17.63351,0 31.00109,9.50593 37.84658,20.9831 1.60935,2.69585 7.25354,12.91019 5.62119,25.9482 z m -20.19,-9.8455 c -0.69302,-3.36268 -5.59036,-19.60707 -23.27007,-19.60707 -12.38195,0 -21.73002,8.11526 -24.35579,19.60707 z M 564.34641,80.95703 c 0.298,-1.078031 -0.52516,-2.156061 -1.64554,-2.156061 h -16.9682 c -0.75154,0 -1.43301,0.425052 -1.77336,1.091891 -4.07188,8.256945 -12.56984,13.945868 -22.40148,13.945868 -13.78956,0 -24.96951,-11.179179 -24.96951,-24.968964 0,-13.789938 11.17995,-24.969425 24.96951,-24.969425 10.07265,0 18.75542,5.972829 22.69947,14.556033 0.32649,0.695176 1.02105,1.149181 1.78723,1.149181 h 16.81189 c 1.10652,0 1.91581,-1.049848 1.64553,-2.12811 -0.15554,-0.62418 -0.28337,-1.106598 -0.28337,-1.106598 -5.39092,-18.457427 -22.44383,-31.949444 -42.66075,-31.949444 -24.77084,0 -44.80296,20.259278 -44.44798,45.115125 0.35421,24.175148 20.95384,44.136424 45.11482,43.781444 20.06061,-0.29799 36.88636,-13.888883 42.09325,-32.36094 z M 425.3405,113.31797 c -23.76365,-0.43968 -43.15742,-19.833452 -43.5971,-43.597023 -0.46818,-25.224688 20.07524,-45.753551 45.28576,-45.285378 23.76288,0.439837 43.15665,19.833687 43.5971,43.597104 0.46818,25.224688 -20.07524,45.753477 -45.28576,45.285297 z m 25.79266,-43.62536 c 0.45354,-14.442532 -11.3355,-26.232031 -25.77803,-25.778026 -13.08113,0.411423 -23.7213,11.065909 -24.14712,24.146503 -0.45354,14.442147 11.3355,26.231954 25.77803,25.777641 13.08113,-0.411192 23.7213,-11.065216 24.14712,-24.146118 z M 297.34437,110.01227 V 1.7219923 c 0,-0.93634678 0.76617,-1.70245566 1.70252,-1.70245566 h 47.29937 c 11.74745,-0.05674854 33.58143,8.21438516 33.58143,34.47475236 0,18.173751 -11.69048,32.715539 -33.97799,34.375475 l 37.58169,39.979006 c 1.02105,1.09266 0.25488,2.86602 -1.23435,2.86602 h -21.94793 c -0.55288,0 -1.09189,-0.24102 -1.46074,-0.63835 L 320.24251,68.883933 h -1.06417 V 110.0269 c 0,0.93635 -0.76617,1.70252 -1.70252,1.70252 h -18.44356 c -0.93635,0 -1.70252,-0.76617 -1.70252,-1.70252 z M 319.1922,51.561441 h 18.89711 c 6.9379,0 12.17328,-1.475516 15.70537,-4.383812 3.51823,-2.922618 5.27773,-6.951758 5.27773,-12.087497 0,-5.135738 -1.60319,-8.824375 -4.79493,-11.64766 -3.20637,-2.80904 -7.84575,-4.241897 -13.932,-4.241897 H 319.1922 Z m 424.43688,30.998775 c 0,26.345534 22.32987,30.772384 30.93872,30.772384 4.05031,0 7.1227,-0.83778 9.69457,-1.40452 0.77773,-0.17094 1.33214,-0.8655 1.33214,-1.66016 V 96.406751 c 0,-1.091891 -1.00873,-1.901184 -2.07136,-1.659397 -5.67506,1.319047 -18.11707,1.333678 -18.11707,-13.761833 V 42.779572 h 18.50208 c 0.93173,0 1.70175,-0.766095 1.70175,-1.702442 V 27.613527 c 0,-0.936347 -0.77002,-1.702442 -1.70175,-1.702442 H 765.40608 V 1.7078085 c 0,-1.33359342 -1.46074,-2.14226049 -2.59575,-1.44709004 L 744.4661,11.695556 c -0.49667,0.31209 -0.79466,0.851259 -0.79466,1.447102 v 12.768427 h -11.80367 c -0.93635,0 -1.70252,0.766095 -1.70252,1.702442 V 41.07713 c 0,0.936347 0.76617,1.702442 1.70252,1.702442 h 11.77518 V 82.560216 Z M 573.21321,111.71479 h 18.34423 c 0.93635,0 1.70252,-0.76617 1.70252,-1.70252 V 77.481151 h 1.00719 l 30.65843,33.864799 c 0.21252,0.24101 0.52438,0.36884 0.83701,0.36884 h 22.69948 c 1.48922,0 2.25539,-1.77336 1.2482,-2.86602 L 612.35574,68.883933 646.29138,28.720125 c 0.93634,-1.106598 0.14168,-2.794871 -1.30519,-2.794871 h -21.21026 c -0.58136,0 -1.14887,0.255339 -1.51771,0.709344 l -27.77854,33.197957 h -1.23435 V 1.7078085 c 0,-1.33359342 -1.47536,-2.15644738 -2.59651,-1.44709004 L 572.30536,11.723892 c -0.49667,0.312167 -0.79467,0.85126 -0.79467,1.447103 v 96.841275 c 0,0.93635 0.76617,1.70252 1.70252,1.70252 z M 724.03665,45.404192 c 1.60318,2.695539 7.24975,12.910342 5.61808,25.948277 -0.24102,1.901107 -0.596,3.546798 -0.93635,4.880399 -0.19867,0.751927 -0.86551,1.262913 -1.64554,1.262913 h -64.89206 c 1.12038,4.242052 5.94457,18.18792 24.00467,18.18792 8.69662,0 15.32189,-3.717667 18.38658,-7.192776 0.3827,-0.425822 0.92172,-0.681469 1.48922,-0.681469 h 17.80522 c 1.2767,0 2.11371,1.347538 1.51771,2.482551 -3.88707,7.419931 -11.06598,14.811373 -21.18099,19.337563 -5.4764,2.45406 -11.47718,3.70303 -17.84757,3.70303 -8.28544,0 -15.98874,-1.98665 -22.88351,-5.87372 -11.77595,-6.6399 -22.5578,-19.691775 -22.5578,-38.589116 0.0285,-3.617717 0.53902,-15.18029 8.61116,-26.118529 1.09266,-1.475516 5.78902,-7.618521 14.10218,-12.37125 6.90941,-3.943976 14.48565,-5.958584 22.5293,-5.958584 17.63505,0 30.99878,9.505382 37.8512,20.982791 z m -14.57036,16.116637 c -0.69456,-3.362378 -5.58959,-19.606685 -23.26698,-19.606685 -12.38504,0 -21.73464,8.115108 -24.35888,19.606685 z"/></svg>',
    'empower': '<svg viewBox="0 0 130.8 35.3" xmlns="http://www.w3.org/2000/svg"><path fill="#C5D0DC" d="M37.5,18.4h4.3v1.5c1-1.3,2.2-1.9,3.9-1.9c3.1,0,5.3,2.5,5.3,6.4s-2.1,6.4-5.3,6.4c-1.5,0-2.6-0.5-3.4-1.5v6\n\th-4.7V18.4H37.5z M44.2,21.7c-1.4,0-2,0.9-2,2.8c0,1.8,0.7,2.7,2,2.7s2-0.9,2-2.7C46.1,22.6,45.5,21.7,44.2,21.7z"/><path fill="#C5D0DC" d="M58.4,18c4.3,0,6.8,2.5,6.8,6.5S62.6,31,58.4,31c-4.3,0-6.8-2.5-6.8-6.5C51.6,20.4,54.2,18,58.4,18z M58.4,27.6\n\tc1.5,0,2-1,2-3.1s-0.5-3.1-2-3.1s-2,1-2,3.1C56.5,26.6,57,27.6,58.4,27.6z"/><path fill="#C5D0DC" d="M65,18.4h4.8l1.8,7.4l1.9-7.4h4.1l1.9,7.4l1.8-7.4h4.6l-3.8,12.1h-4.9l-1.8-7l-1.8,7h-4.7L65,18.4z"/><path fill="#C5D0DC" d="M99,26.9c-0.7,2.6-2.9,4-6.7,4c-4.2,0-6.8-2.5-6.8-6.4c0-4.1,2.6-6.6,6.9-6.6s6.9,2.7,6.9,7.2\n\tc0,0.1,0,0.2,0,0.3h-9c0,1.5,0.8,2.4,2.2,2.4c0.9,0,1.6-0.4,1.8-1H99V26.9z M94.6,23.1c-0.1-1.5-0.8-2.3-2.2-2.3\n\tc-1.3,0-2,0.8-2.1,2.3H94.6z"/><path fill="#C5D0DC" d="M100.6,18.4h4.4v2.2c0.6-1.8,1.8-2.5,3.8-2.5c0.1,0,0.3,0,0.4,0v4.8c-0.4,0-0.7-0.1-1-0.1\n\tc-1.9,0-2.8,0.8-2.8,2.7v5h-4.8V18.4z"/><polygon fill="#8EB7EA" points="116.4,12.4 109.6,12.4 109.2,12 109.2,5.2 109.6,4.8 116.4,4.8 116.8,5.2 116.8,12 "/><polygon fill="#8EB7EA" points="125.7,21.6 118.9,21.6 118.5,21.2 118.5,14.4 118.9,14 125.7,14 126.1,14.4 126.1,21.2 "/><polygon fill="#8EB7EA" points="130.4,12.4 118.9,12.4 118.5,12 118.4,0.4 118.9,0 124.6,0 130.8,6.2 130.8,12 "/><polygon fill="#8EB7EA" points="116.4,17.8 113.4,17.8 113,17.4 113,14.4 113.4,14 116.4,14 116.8,14.4 116.8,17.4 "/><path fill="#C5D0DC" d="M15.1,30.5V18.4h4.3v1.8c0.5-0.7,1.1-1.2,1.8-1.6c0.7-0.3,1.4-0.5,2.3-0.5c0.8,0,1.5,0.2,2,0.5\n\t\tc0.6,0.3,1.1,0.9,1.5,1.6c0.6-0.7,1.2-1.3,1.9-1.6s1.5-0.5,2.3-0.5c1.4,0,2.5,0.4,3.3,1.1c0.8,0.7,1.2,1.8,1.2,3.1v8.3H31v-6.5\n\t\tc0-0.8-0.1-1.3-0.4-1.7c-0.3-0.3-0.7-0.5-1.2-0.5c-0.6,0-1,0.2-1.3,0.5c-0.3,0.4-0.4,0.9-0.4,1.7v6.4H23v-6.3\n\t\tc0-0.8-0.1-1.4-0.4-1.8c-0.3-0.4-0.7-0.5-1.3-0.5c-0.5,0-0.9,0.2-1.2,0.5c-0.3,0.4-0.4,0.9-0.4,1.6v6.5H15.1z"/><path fill="#C5D0DC" d="M13.5,26.9c-0.7,2.6-2.9,4-6.7,4c-4.2,0-6.8-2.5-6.8-6.4c0-4.1,2.6-6.6,6.9-6.6c4.3,0,6.9,2.7,6.9,7.2\n\tc0,0.1,0,0.2,0,0.3h-9c0,1.5,0.8,2.4,2.2,2.4c0.9,0,1.6-0.4,1.8-1h4.7V26.9z M9.2,23.1c-0.1-1.5-0.8-2.3-2.2-2.3\n\tc-1.3,0-2,0.8-2.1,2.3H9.2z"/></svg>',
    'merrill': "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"8 71 39 41\"><path fill=\"#E8EEF6\" fill-rule=\"evenodd\" d=\"M55.874 99.311l1.801-6.937h6.47v3.001c-.667.4-.6 1-.6 1.667v7.537c0 .668-.067 1.268.6 1.668v3.002h-6.203v-3.002c.667-.4.6-1 .6-1.668v-4.535h-.066l-2.268 9.205h-2.401l-2.135-9.205v4.535c0 .668-.066 1.268.533 1.668v3.002h-5.136v-3.002c.601-.4.533-1 .533-1.668v-7.537c0-.667.067-1.267-.533-1.667v-3.001h7.071l1.734 6.937zM70.748 96.576c-4.336.066-5.47 1.4-5.403 4.803v3.334c0 1.535.066 2.869 1.334 3.869 1.067.734 2.935 1.066 4.869.934 1.868-.133 3.802-.732 4.803-1.6v-3.135h-4.603v.467c0 .666-.067 1.4-.867 1.4s-.934-.867-.867-1.469v-1.133h6.337v-2.936c.066-3.001-1.001-4.534-5.603-4.534zm1.067 4.668h-1.801v-.467c0-.533.067-1.266.867-1.266.867 0 .934.732.934 1.266v.467zM82.421 97.844c.466-.867 1-1.268 2-1.268.2 0 .4 0 .534.066v4.203h-.333c-1.667 0-2.001.934-2.001 2.4v1.201c0 .4 0 .934.067 1.334s.2.533.601.732v2.736h-5.87v-2.803c.6-.4.534-1 .534-1.666v-3.469c0-.668.066-1.201-.534-1.668v-2.801h5.003v1.003h-.001zM91.425 97.844c.467-.867 1.001-1.268 2.001-1.268.2 0 .4 0 .534.066v4.203h-.334c-1.667 0-2 .934-2 2.4v1.201c0 .4 0 .934.066 1.334.067.4.2.533.602.732v2.736h-5.871v-2.803c.6-.4.534-1 .534-1.666v-3.469c0-.668.066-1.201-.534-1.668v-2.801h5.002v1.003zM100.631 104.848c0 .6-.068 1.268.6 1.666v2.736h-5.87v-2.736c.667-.398.601-.934.601-1.6v-3.67c0-.6.066-1.266-.601-1.6v-2.801h5.27v8.005zM95.561 94.042c0-1.334 1.4-1.868 2.535-1.868 1.201 0 2.535.667 2.535 2.001 0 1.268-1.334 1.868-2.469 1.868-1.267 0-2.601-.601-2.601-2.001zM107.633 104.848c0 .6-.066 1.268.535 1.6v2.803h-5.736v-2.803c.6-.332.533-.934.533-1.533v-8.137c0-.602.066-1.269-.533-1.602v-2.801h5.201v12.473zM119.975 109.25v-3.002c.6-.4.533-1 .533-1.668v-7.537c0-.667.066-1.267-.533-1.667v-3.001h6.402v3.001c-.666.4-.6 1-.6 1.667v8.604h.732c1.334 0 1.334-.799 1.334-1.867v-2.734h4.604v8.205h-12.472v-.001zM139.584 96.844h5.068v2.801c-.533.4-.666 1.133-.865 1.734l-2.201 7.471c-.803 2.668-1.402 4.869-4.67 4.869-.734 0-1.4-.068-2.135-.268v-2.734c.867 0 1.533-.268 1.801-1.135l-3.002-8.537c-.199-.6-.266-1.066-.865-1.4v-2.801h5.936v2.801c-.268.133-.467.199-.467.6 0 .201.066.602.133.801l.867 2.936.734-2.936c.066-.199.199-.6.199-.801 0-.4-.266-.467-.533-.6v-2.801zM151.123 97.643c1.201-.865 2.334-1.066 3.336-1.066.934.066 1.801.4 2.268.867.867.801.934 1.668.934 2.734v4.67c0 .6-.066 1.268.533 1.666v2.736h-4.936c-.268-1.268-.268-2.602-.268-3.869v-3.602c0-.066.066-.668-.133-1.135-.268-.467-.801-.801-1.602-.467v4.67c0 .6 0 1.268.602 1.666v2.736h-5.805v-2.736c.602-.398.602-.934.602-1.6v-3.736c0-.666 0-1.133-.602-1.533v-2.801h5.07v.8h.001zM165.797 101.111c0-.6.068-1.6-.867-1.6-.867 0-.867.934-.867 1.533v3.936c0 .666 0 1.668.867 1.668 1 0 .867-1.4.867-2.002v-.666h4.336v3.867c-1.334 1.268-3.668 1.668-5.469 1.668-5.203 0-5.27-3.068-5.27-4.535v-4.135c0-2.67 1-4.27 5.201-4.27 1.936 0 3.938.332 5.537 1.533v3.402h-4.336v-.399h.001zM176.203 97.377c1.066-.6 2.201-.801 3.135-.801 1 .066 1.867.332 2.334.867.801.801.934 1.668.934 2.734v4.67c0 .6-.066 1.268.535 1.6v2.803h-4.736c-.268-1.268-.268-2.602-.268-3.869v-3.602c0-.066.066-.668-.133-1.135-.268-.467-1-.801-1.801-.467v4.67c0 .6-.066 1.268.6 1.6v2.803h-5.602v-2.803c.6-.332.6-.934.6-1.533v-8.137c0-.602.066-1.269-.6-1.602v-2.801h5.002v5.003zM114.771 104.848c0 .6 0 1.268.6 1.6v2.803h-5.803v-2.803c.6-.332.6-.934.6-1.533v-8.137c0-.602.066-1.269-.6-1.602v-2.801h5.203v12.473zM43.352 102.119l-.133-.533c-2.757-1.201-3.246-4.002-4.802-6.315-.178-.268-.579-.756-.534-.756 1.2.133 2.535-.133 3.602-.661 1.245-.667 2.268-2.224 2.09-3.868-.444-4.446-7.063-5.292-10.621-6.537-1.112-.4-2.001-.889-2.445-1.957-.401-.978.266-2.172 1.244-2.573.667-.311 1.378-.133 2.001.089 1.69.667 3.157 2.039 5.151 1.728 2.268-.355 3.78-2.483 4.402-4.662-.356.044-.222.089-.578.089-2.979.178-6.619-.178-9.509.222-1.734.222-3.424 1.067-4.136 2.757-.311.711-.399 1.505-.178 2.261.979 3.557 5.158 3.78 8.354 4.891 2 .711 5.024 1.957 4.757 4.447-.133 1.245-1.868 2.179-3.113 2.268-3.417.178-7.419-.534-10.131-3.779-1.112-1.334-1.912-4.313-3.78-6.937.711.134 1.646.178 2.09-.045-.133-1.156-.622-1.601-1.068-2.172.756-.8 1.068-1.912.935-3.023-.222-1.512-.978-2.89-2.446-3.424-.533-.223-1.111-.356-1.683-.178-.312.089-.756.223-1.067.489.667.178 1.156.845 1.156 1.468 0 .578-.356 1.2-1.067 1.112 0 0-.356-.044-.8-.4h-4.27c-.489.578-1.022.311-1.022.311a.933.933 0 0 1-.489-.667c-.267-.755.489-1.467 1.245-1.779.044 0-.133-.133-.178-.133-1.868-.978-4.225-.267-5.247 1.557-.8 1.378-.355 2.935.534 4.269.044.089-.223.355-.356.578-.355.616-.533 1.417-.311 2.128.756 0 1.334-.312 2-.533-.844 3.29-2.267 6.358-3.156 9.693-.178.577-.178 1.2-.178 1.822.044 1.239.445 2.217 1.201 3.374-1.022 2 .089 4.135.623 6.137.578 2.045.089 4.135-.445 6.084h4.313c0-.666-.089-1.594.044-2.35.223-1.334.4-2.09.667-3.512.578.531 1.645.531 2.134.043 1.111 2.4 4.046 3.068 6.44 3.336 0 0 .4-.891.312-3.959.711-.311 1.29-.355 1.29-.355s.667-.088.622.936c.4-.045 1.467-.18 1.467-.18-.089 2.27-1.334 4.27-2.757 6.041h5.113c.623-1.771 1.868-3.994 2.534-4.752.223-.311.356-.266.579 0 .444.445.622.668 1.245.891.712.221 1.423.09 2.09-.223-.267.889-.667 1.512-1.112 2.223-.445.713-.8 1.195-1.245 1.861h5.863c.403-2.664 1.381-4.619 2.759-6.842zm-28.89-7.337h1.201c-.266-1.906-.978-2.617-1.289-3.017-1.023-1.291-2.446-1.69-2.312-2.223-.223-.489 2.4-6.003 2.801-9.776a10.296 10.296 0 0 1-.578-.134c-.979-.355-1.689-1.066-1.912-2.089-.133-.399-.045-.889.133-1.245.223-.489.89-.977 1.334-.933-.534 1.022.178 2.401 1.245 2.756a1.604 1.604 0 0 0 1.778-.489c1.379-.044 2.802.045 4.181.089.622.578 1.6.534 2.35.178.889-.4 1.2-1.512.8-2.534 0-.044.133 0 .178.044.8.489 1.022 1.378.934 2.223-.045.801-.534 1.602-1.29 1.823 0 0-.972.312-3.062.223-.89.927-.979 1.995-.979 1.995-.088.667.089 1.334.223 1.689.089.222.044.311-.089.4-.889.4-1.379.4-2.445-.044-.4-.134-.845.444-.845.667-.045.223.355.756.488.711 1.112-.445 2.402-.445 3.824.134.268.088.534-.267.623-.534.133-.4-.223-.8-.178-1.2.088-.756.667-1.334 1.245-1.779 2.217 3.513 5.507 8.048 2.617 11.649-.889 1.061-2.929 2.083-4.084 3.329-1.201 1.334-1.957 2.625-3.024 4.135-.445.623-1.423 1.557-2.135.49-1.734-2.58-3.468-4.49-4.357-6.003-.623-1.061-1.289-3.462.178-3.595 1.068.043 2.314 1.732 2.446 3.06zm-2.045 3.823c.934.934 2.4 2.4 2.001 4.713 0 0-.222 1.557-.756 4.27h-.845c.444-2.357.311-3.557.311-3.557-.267-2.18-1.245-3.781-1.156-5.336.046-.222.268-.267.445-.09zm11.6 2.135c-1.017.979-2.261 1.021-3.462 1.557-.4.133 0 .533.222.621.268.09.579.135.801.135 0 0 .8 0 1.772-.135.089 1.023.044 1.689.044 1.689-.661.045-1.505-.178-2.172-.443-.845-.355-1.467-.756-1.689-1.557-.4-1.334 1.6-3.201 2.268-3.602.4-.223 1.022-.4 1.467-.268.439.135.794.355.973.801.22.401.132.847-.224 1.202zm4.446-.888c-.89.221-1.646.398-2.58.576a3.307 3.307 0 0 0-.4-1.822c-.222-.4-.533-.711-.933-1.021-.356-.268-.756-.4-1.328-.49 1.238-1.156 3.15-2.09 4.04-3.773.444-.845.533-1.6.667-2.623.933 1.022 2.179 1.689 3.379 2.356-2.534 1.594-1.823 5.464.044 7.331-.844.178-1.734.4-2.712.533-.044 0 .089-.4.133-.889.046-.135-.132-.223-.31-.178zm7.87-4.581c.178.177.312.311.489.533 1.684 2.223 2.217 4.713 4.484 6.713-.845 1.646-1.556 3.381-2.223 5.07h-1.689c0-.045.044-.09.044-.09 1.022-1.557 2.624-4.225 1.022-5.379-2.572-1.514-7.641-2.09-7.241-6.315.088-.801.578-1.55 1.422-1.772 1.291-.355 2.847.223 3.692 1.24zm-.666-17.196c0-.222.133-.311.4-.311 0 0 .534-.089 4.841 0-1.423 2.09-3.818 1.334-3.818 1.334-.49-.178-1.423-.711-1.423-1.023zm-19.915 2.091c0-.089.355 0 .534.044.667.26 1.067.927.934 1.594-.845.134-1.779-.889-1.468-1.638zm6.137.133c.178-.089.489-.133.489-.089.267.661-.667 1.594-1.467 1.55-.09-.623.311-1.245.978-1.461zm-4.491 5.373c.267-.178.533-.4 1.289-.444.489-.044.889 0 1.378.178.489.134.89.489.623.801-.223.267-.845-.267-1.646-.223-.711 0-.844.045-1.289.223-.533.177-.711-.312-.355-.535zm15.022 16.58c.134.133.044.223-.044.445 0 0-1.556 2.09-2.89 4.891H28.33c1.512-2.713 1.69-5.07 1.69-5.07.444-.088.711-.133.711-.133 1.111-.223 1.556-.356 1.689-.133zm2.001.223c-.045-.135-.045-.312 0-.312.8.312 1.512.535 2.134.801.445.135 0 .49-.222.623-.889.354-1.734-.269-1.912-1.112z\"/></svg>",
    'house': '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M4 10.8 12 4l8 6.8V20a1 1 0 0 1-1 1h-5.2v-6.2H10.2V21H5a1 1 0 0 1-1-1z" stroke="#3D8BFF" stroke-width="1.7" stroke-linejoin="round"/></svg>',
}

def account_logo(institution):
    text = str(institution).lower()
    if "american express" in text:
        key = "amex"
    elif "bank of america" in text:
        key = "bofa"
    elif "chase" in text:
        key = "chase"
    elif "wells" in text:
        key = "wells"
    elif "rocket" in text:
        key = "rocket"
    elif "merrill" in text:
        key = "merrill"
    elif "empower" in text or text.strip() == "home":
        key = "rocket" if text.strip() == "home" else "empower"
    else:
        return ""
    src = "data:image/svg+xml," + quote(LOGOS[key])
    return f"<img class='acct-logo' alt='' src='{src}'>"


def account_cards(accts):
    rows = accts.sort_values(["Institution", "Account"]).to_dict("records")
    per_row = 3 if len(rows) > 4 else max(1, min(len(rows), 2))
    for start in range(0, len(rows), per_row):
        columns = st.columns(per_row)
        for column, row in zip(columns, rows[start : start + per_row]):
            kind = "owed" if row.get("Debt") or row["Balance"] < 0 else "held"
            as_of = html.escape(f"As of {row['As of']:%b %d, %Y}")
            pending_amt = row.get("PendingAmount")
            if pending_amt is None or pd.isna(pending_amt):
                pending_amt = 0.0
            bits = []
            left = credit_left(row)
            if left is not None:
                bits.append(f"<span class='money'>Credit left {html.escape(money(left))}</span>")
            elif pd.notna(row["Available"]) and float(row["Available"]) != 0 and not is_credit_card(row.get("Institution"), row.get("Account"), row.get("Id")):
                bits.append(f"<span class='money'>Available {html.escape(money(row['Available']))}</span>")
            if is_credit_card(row.get("Institution"), row.get("Account"), row.get("Id")) and pending_amt:
                bits.append("Includes pending")
            bits.append(as_of)
            meta_html = " · ".join(bits)
            extra = []
            if row.get("Id") == "manual-house":
                extra.append(str(row.get("Address") or HOME_ADDRESS))
                note = row.get("Note")
                if isinstance(note, str) and note.strip():
                    extra.append(note.strip())
                apr = row.get("Apr")
                if apr is not None and not (isinstance(apr, float) and pd.isna(apr)) and float(apr) > 0:
                    extra.append(f"Mortgage APR {format_apr(apr)}")
            if extra:
                meta_html += "<br>" + "<br>".join(html.escape(line) for line in extra)
            label = asset_label(row["Account"])
            with column:
                st.markdown(
                    (
                        f"<div class='acct {kind}'>"
                        f"{account_logo(row['Institution'])}"
                        f"<div class='acct-copy'>"
                        f"<div class='acct-inst'>{html.escape(str(row['Institution']))}</div>"
                        f"<div class='acct-name'>{html.escape(label)}</div>"
                        f"<div class='acct-bal' style='color:{tone(row['Balance'])}'>"
                        f"{money(row['Balance'])}</div>"
                        f"<div class='acct-meta'>{meta_html}</div>"
                        f"</div></div>"
                    ),
                    unsafe_allow_html=True,
                )
                if st.button(label, key=f"acct_{row['Id']}", width="stretch"):
                    st.session_state["open_account"] = row["Id"]


def style_detail(view):
    show = view.copy()
    if "Description" in show.columns:
        show["Description"] = show["Description"].map(redact_account_numbers)

    def fmt_date(value):
        if pd.isna(value):
            return ""
        return f"{value:%b %d, %Y}"

    fmt = {"Amount": money}
    for col in ("Market value", "Cost basis", "Purchase price"):
        if col in show.columns:
            fmt[col] = money
    for col in show.columns:
        if pd.api.types.is_datetime64_any_dtype(show[col]):
            fmt[col] = fmt_date
    styler = show.style.format(fmt, na_rep="").map(paint_amount, subset=["Amount"])
    if "Pending" in show.columns:
        styler = styler.map(paint_pending, subset=["Pending"])
    return styler


def period_change(change, span):
    period = {"Day": "since yesterday", "Week": "this week", "Month": "this month", "Quarter": "this quarter"}[span]
    if change > 0:
        return f"Up {money(change)} {period}"
    if change < 0:
        return f"Down {money(abs(change))} {period}"
    return f"No change {period}"


def render_manual_account(summary):
    if st.button("All accounts", icon=":material/arrow_back:"):
        st.session_state.pop("open_account", None)
        st.rerun()
    saved = load_home()
    st.title(summary.Account)
    st.caption(f"{summary.Institution} · amount you entered")
    if summary.Id == "manual-house":
        st.caption(saved["address"])
        if saved["note"]:
            st.caption(saved["note"])
        if saved["apr"] > 0:
            st.caption(f"Mortgage APR {format_apr(saved['apr'])}")
    st.metric("Balance", money(summary.Balance), border=True)
    st.caption("This amount is included in net worth.")
    return True


def render_account_detail(data, accts, tx):
    open_id = str(st.session_state.get("open_account") or "")
    matched = accts.loc[accts.Id.astype(str) == open_id]
    if matched.empty:
        st.session_state.pop("open_account", None)
        return False
    summary = matched.iloc[0]
    if open_id.startswith("manual-"):
        return render_manual_account(summary)
    account = find_account(data, open_id)
    if account is None:
        st.session_state.pop("open_account", None)
        return False
    if st.button("All accounts", icon=":material/arrow_back:"):
        st.session_state.pop("open_account", None)
        st.rerun()

    st.title(asset_label(summary.Account))
    st.caption(f"{summary.Institution} · as of {summary['As of']:%b %d, %Y}")
    for issue in data.get("errlist") or []:
        if isinstance(issue, dict) and str(issue.get("account_id") or "") == str(account.get("id") or ""):
            st.warning(issue.get("msg") or "This account reported a problem.")

    ledger = transaction_frame(account)
    money_in = float(ledger.loc[ledger.Amount > 0, "Amount"].sum()) if not ledger.empty else 0.0
    money_out = float(-ledger.loc[ledger.Amount < 0, "Amount"].sum()) if not ledger.empty else 0.0
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Balance", money(summary.Balance), border=True)
    left = credit_left(summary)
    if left is not None:
        c2.metric("Credit left", money(left), border=True)
    else:
        c2.metric("Available", money(summary.Available) if pd.notna(summary.Available) else "—", border=True)
    c3.metric("Money in", money(money_in), help="Last 90 days on this account, including transfers.", border=True)
    c4.metric("Money out", money(money_out), help="Last 90 days on this account, including transfers.", border=True)
    if not ledger.empty:
        pending_n = int((ledger.Pending == "Pending").sum())
        st.caption(f"{len(ledger):,} transactions · {pending_n} pending")

    holdings = holdings_frame(account)
    if not holdings.empty:
        st.subheader("Holdings")
        if st.session_state.get("blur_money"):
            html_table(holdings, 360)
        elif "Amount" in holdings.columns:
            st.dataframe(style_detail(holdings), hide_index=True)
        else:
            st.dataframe(holdings.style.format(
                {col: money for col in ("Market value", "Cost basis", "Purchase price") if col in holdings.columns},
                na_rep="",
            ), hide_index=True)

    facts = detail_facts(account, data)
    if facts:
        st.subheader("Details")
        st.dataframe(pd.DataFrame(facts, columns=["Field", "Value"]), hide_index=True)

    st.subheader("Transactions")
    st.caption("Everything reported for this account over the last 90 days.")
    if ledger.empty:
        st.info("No transactions in the last 90 days.")
        return True
    search = st.text_input("Search this account", placeholder="Coffee, rent, paycheck")
    view = ledger
    if search:
        view = view[view.Description.str.contains(search, case=False, na=False)]
    if view.empty:
        st.info("Nothing matches that filter.")
    elif st.session_state.get("blur_money"):
        shown = view.copy()
        shown["Description"] = shown["Description"].map(redact_account_numbers)
        html_table(shown, 520)
    else:
        st.dataframe(style_detail(view), hide_index=True, height=520)
    return True


def _plan_year(text):
    digits = "".join(ch for ch in str(text) if ch.isdigit())
    if len(digits) != 4:
        return 0
    year = int(digits)
    if year < 1940 or year > 2010:
        return 0
    return year


def metric_card(slot, label, value, note):
    slot.markdown(
        "<div class='stat'>"
        f"<div class='stat-label'>{html.escape(label)}</div>"
        f"<div class='stat-value'>{html.escape(value)}</div>"
        f"<div class='stat-note'>{html.escape(note)}</div>"
        "</div>",
        unsafe_allow_html=True,
    )


def render_planning(accts, tx):
    plan = load_plan()
    snap = build_snapshot(
        accts,
        tx,
        plan["birth_year"],
        datetime.now(),
        birth_month=plan["birth_month"],
        birth_day=plan["birth_day"],
    )
    st.subheader("Planning")
    st.markdown(
        "<p class='soft'>From the linked accounts and the last 90 days. Projections are in today's dollars.</p>",
        unsafe_allow_html=True,
    )

    if snap["unusual"]:
        labels = []
        for name in snap["unusual_names"]:
            low = name.lower()
            if "wellstar" in low:
                label = "Wellstar"
            elif "colon" in low:
                label = "the colonoscopy"
            elif "endo" in low:
                label = "the endoscopy"
            else:
                label = name.split()[0]
            if label not in labels:
                labels.append(label)
        normalized_note = f"True spending without {', '.join(labels[:2])}."
    else:
        normalized_note = "True spending. No one-time medical bill in this window."

    c1, c2, c3, c4 = st.columns(4)
    metric_card(c1, "Liquid net worth", money(snap["liquid"]), "Checking, savings, and the taxable brokerage, minus cards.")
    metric_card(c2, "Investable net worth", money(snap["investable"]), "Cash, brokerage, and retirement, minus cards.")
    metric_card(c3, "True monthly spending", money(snap["true_monthly"]), "Purchases and the mortgage. Transfers and property tax are left out.")
    metric_card(c4, "Normalized spending", money(snap["normalized_monthly"]), normalized_note)

    d1, d2 = st.columns(2)
    runway = "—" if not snap["essential_monthly"] else f"{snap['runway']:.1f} months"
    metric_card(d1, "Emergency fund runway", runway, "Cash left after the earmarks, in months of essentials.")
    rate = snap["savings_rate"]
    gross_note = "Employee 401k deposits versus gross pay. Employer match is separate."
    if snap["gross_year"]:
        gross_note = (
            f"Employee 401k deposits versus {money(snap['gross_year'])} gross. "
            "The regular deferral is 15% of pay. Employer match is separate."
        )
    metric_card(
        d2,
        "Savings rate",
        "—" if rate is None else f"{rate * 100:.1f}%",
        gross_note,
    )

    e1, e2, e3, e4 = st.columns(4)
    if snap["home_equity"] is None:
        metric_card(e1, "Home equity", "—", "House value minus the mortgage.")
        metric_card(e2, "Net sale proceeds", "—", "Equity after selling costs.")
    else:
        cost_pct = f"{snap['sale_cost_rate'] * 100:.0f}%"
        metric_card(e1, "Home equity", money(snap["home_equity"]), "House value minus the Rocket mortgage.")
        metric_card(
            e2,
            "Net sale proceeds",
            money(snap["net_sale_proceeds"]),
            f"Equity after {cost_pct} selling costs.",
        )
    qualified = snap["chase_qualified"]
    goal = snap["chase_goal"]
    metric_card(
        e3,
        "Chase direct deposits",
        money(qualified),
        f"{money(snap['chase_remaining'])} left of the {money(goal)} payroll goal. Counted since Nov 6.",
    )
    metric_card(
        e4,
        "Roof replacement",
        f"{money(snap['roof_low'])}–{money(snap['roof_high'])}",
        "Quotes in progress. Not reserved from cash.",
    )

    left, right = st.columns(2)
    with left:
        with st.container(border=True):
            st.subheader("Retirement projections")
            year_key = "plan_birth_year"
            if year_key not in st.session_state:
                st.session_state[year_key] = str(plan["birth_year"] or "")
            entered = st.text_input(
                "Birth year",
                key=year_key,
                placeholder="1980",
                max_chars=4,
            )
            year = _plan_year(entered)
            if entered.strip() == "" and plan["birth_year"]:
                st.session_state[year_key] = str(plan["birth_year"])
                st.rerun()
            elif year and year != plan["birth_year"]:
                save_plan(year)
                st.rerun()
            cols = st.columns(4)
            for column, item in zip(cols, snap["projections"]):
                if item["value"] is None:
                    shown = "—"
                    detail = "Add a birth year."
                elif item["years"] <= 0:
                    shown = money(item["value"])
                    detail = "Already this age."
                else:
                    shown = money(item["value"])
                    detail = years_from_now(item["years"])
                metric_card(column, f"Age {item['age']}", shown, detail)
            rate_pct = f"{NOMINAL_RETURN * 100:.0f}%"
            inflation_pct = f"{INFLATION * 100:.1f}%"
            birthday = datetime(2000, plan["birth_month"], plan["birth_day"])
            st.caption(
                f"Today's dollars, using {rate_pct} growth and {inflation_pct} inflation. "
                "Pay rises with inflation, so contributions stay flat here. "
                f"Includes the employer match and a {money(snap['roth_annual'])} Roth IRA deposit each January. "
                f"Birthday is {birthday:%B} {birthday.day}."
            )
    with right:
        with st.container(border=True):
            st.subheader("Cash earmarks")
            lines = []
            for label, amount, note in snap["earmarks"]:
                lines.append(
                    "<div class='earmark'>"
                    f"<b>{html.escape(label)}</b>"
                    f"<span class='money'>{html.escape(money(amount))}</span>"
                    f"<i>{html.escape(note)}</i>"
                    "</div>"
                )
            leftover = snap["unallocated"]
            if leftover >= 0:
                tail = f"Unallocated cash <span class='money'>{html.escape(money(leftover))}</span>."
            else:
                tail = f"Earmarks exceed cash by <span class='money'>{html.escape(money(-leftover))}</span>."
            st.markdown("".join(lines) + f"<p class='soft' style='margin-top:10px'>{tail}</p>", unsafe_allow_html=True)


st.set_page_config(page_title="JoeMoney", page_icon="💰", layout="wide", initial_sidebar_state="collapsed")
st.markdown(
    """
    <style>
    .stApp {
        background: #07090D;
        color: #E8EEF6;
    }
    header,
    [data-testid="stHeader"],
    [data-testid="stToolbar"],
    [data-testid="stDecoration"] {
        display: none !important;
        height: 0 !important;
    }
    [data-testid="stMainBlockContainer"],
    .block-container {
        padding-top: 1.4rem;
    }
    .brand {
        color: #E8EEF6;
        font-size: 1.85rem;
        font-weight: 650;
        letter-spacing: -0.03em;
        line-height: 1.15;
        margin: 0;
    }
    [data-testid="stSidebar"],
    [data-testid="stSidebarCollapsedControl"],
    [data-testid="stExpandSidebarButton"] {
        display: none;
    }
    [data-testid="stMetric"] {
        background: #10151D;
        border: 1px solid #243044;
        border-top: 3px solid #3D8BFF;
        border-radius: 14px;
        padding: 14px 16px 8px;
    }
    [data-testid="stHorizontalBlock"] [data-testid="stColumn"]:nth-child(2) [data-testid="stMetric"] {
        border-top-color: #2EE59D;
    }
    [data-testid="stHorizontalBlock"] [data-testid="stColumn"]:nth-child(4) [data-testid="stMetric"] {
        border-top-color: #FF4D5A;
    }
    [data-testid="stMetricLabel"] p {
        color: #93A4B8;
        letter-spacing: 0.01em;
        font-size: 0.8rem;
        font-weight: 600;
    }
    [data-testid="stMetricValue"] {
        letter-spacing: -0.03em;
        color: #E8EEF6;
    }
    [data-testid="stVerticalBlockBorderWrapper"] {
        background: #10151D;
        border-color: #243044;
    }
    .acct {
        background: #10151D;
        border: 1px solid #243044;
        border-left: 4px solid #3D8BFF;
        border-radius: 14px;
        display: flex;
        align-items: center;
        gap: 16px;
        padding: 16px;
        min-height: 148px;
        margin-bottom: 4px;
        position: relative;
    }
    .acct-logo {
        width: 128px;
        height: 128px;
        flex: 0 0 128px;
        object-fit: contain;
        object-position: center;
        background: transparent;
        pointer-events: none;
    }
    .acct-copy { min-width: 0; flex: 1; }
    .acct.owed { border-left-color: #FF4D5A; }
    .acct-inst {
        color: #3D8BFF;
        font-size: 0.78rem;
        letter-spacing: 0.01em;
        font-weight: 650;
    }
    .soft { color: #93A4B8; margin: 0 0 0.55rem; }
    [data-testid="stColumn"]:has(.stat),
    [data-testid="stColumn"]:has(.stat) [data-testid="stVerticalBlock"],
    [data-testid="stColumn"]:has(.stat) [data-testid="stElementContainer"],
    [data-testid="stColumn"]:has(.stat) [data-testid="stMarkdown"] {
        height: 100%;
    }
    .stat {
        background: #10151D;
        border: 1px solid #243044;
        border-top: 3px solid #3D8BFF;
        border-radius: 14px;
        padding: 14px 16px 12px;
        height: 100%;
        box-sizing: border-box;
    }
    [data-testid="stHorizontalBlock"] [data-testid="stColumn"]:nth-child(2) .stat {
        border-top-color: #2EE59D;
    }
    [data-testid="stHorizontalBlock"] [data-testid="stColumn"]:nth-child(4) .stat {
        border-top-color: #FF4D5A;
    }
    .stat-label {
        color: #93A4B8;
        letter-spacing: 0.01em;
        font-size: 0.8rem;
        font-weight: 600;
    }
    .stat-value {
        color: #E8EEF6;
        font-size: 1.85rem;
        font-weight: 650;
        letter-spacing: -0.03em;
        line-height: 1.25;
        margin: 2px 0 8px;
        font-variant-numeric: tabular-nums;
    }
    .stat-note {
        color: #93A4B8;
        font-size: 0.78rem;
        line-height: 1.35;
    }
    .sheet { overflow: auto; border: 1px solid #243044; border-radius: 12px; }
    .sheet table { width: 100%; border-collapse: collapse; }
    .sheet th, .sheet td {
        padding: 8px 10px;
        border-bottom: 1px solid #243044;
        text-align: left;
        font-size: 0.9rem;
        white-space: nowrap;
    }
    .sheet th { color: #93A4B8; font-weight: 600; position: sticky; top: 0; background: #10151D; }
    .acct.owed .acct-inst { color: #FF4D5A; }
    .acct-name {
        color: #E8EEF6;
        font-size: 1.02rem;
        font-weight: 600;
        margin-top: 4px;
        line-height: 1.3;
    }
    .acct-bal {
        font-size: 1.65rem;
        letter-spacing: -0.03em;
        margin-top: 8px;
        font-variant-numeric: tabular-nums;
    }
    .acct-meta {
        color: #93A4B8;
        font-size: 0.84rem;
        line-height: 1.45;
        margin-top: 6px;
    }
    .spend {
        display: grid;
        grid-template-columns: minmax(0, 1.35fr) minmax(80px, 1fr) auto;
        gap: 10px;
        align-items: center;
        margin: 9px 0;
    }
    .spend-label {
        font-size: 0.86rem;
        color: #E8EEF6;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .spend-track {
        background: #1A2330;
        border-radius: 999px;
        height: 8px;
        overflow: hidden;
    }
    .spend-fill {
        background: linear-gradient(90deg, #FF4D5A, #3D8BFF);
        height: 8px;
        border-radius: 999px;
    }
    .spend-amt {
        font-variant-numeric: tabular-nums;
        font-weight: 650;
        font-size: 0.86rem;
        color: #FF4D5A;
    }
    .earmark {
        display: grid;
        grid-template-columns: minmax(0, 1.2fr) auto;
        gap: 4px 16px;
        padding: 8px 0;
        border-bottom: 1px solid #243044;
    }
    .earmark b { font-weight: 600; }
    .earmark i { grid-column: 1 / -1; color: #93A4B8; font-style: normal; font-size: 0.82rem; }
    [data-testid="stColumn"]:has(.acct) {
        position: relative;
    }
    .acct { cursor: pointer; }
    div[class*="st-key-acct_"] {
        position: absolute;
        inset: 0;
        z-index: 4;
        margin: 0;
        height: 100%;
    }
    div[class*="st-key-acct_"] button {
        width: 100%;
        height: 100%;
        min-height: 148px;
        opacity: 0;
        background: transparent;
        border: 0;
        cursor: pointer;
    }
    [data-testid="stColumn"]:has(.acct):hover .acct {
        border-color: #3D8BFF;
    }
    [data-testid="stColumn"]:has(.acct.owed):hover .acct {
        border-color: #FF4D5A;
    }
    [data-testid="stAppDeployButton"] { display: none; }
    footer { visibility: hidden; }
    </style>
    """,
    unsafe_allow_html=True,
)

refresh, updated_slot = top_bar()
if st.session_state.get("blur_money"):
    st.markdown(
        """
        <style>
        [data-testid="stMetricValue"],
        .stat-value,
        .acct-bal,
        .spend-amt,
        .money {
            filter: blur(8px);
            user-select: none;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

try:
    data = load(force=refresh)
except KeyError:
    st.title("JoeMoney")
    st.info("Save your SimpleFIN access first by running `python claim.py` in this folder.")
    st.stop()
except json.JSONDecodeError:
    st.title("JoeMoney")
    st.error("The saved snapshot couldn't be read. Use Refresh now to pull a new one.")
    st.stop()
except RequestException as exc:
    st.title("JoeMoney")
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status in (401, 403):
        st.error("SimpleFIN refused the saved access. Run `python claim.py` again, then refresh this page.")
    else:
        st.error("Couldn't reach SimpleFIN. Check your connection, then use Refresh now.")
    st.stop()

updated = datetime.fromtimestamp(data["_fetched"])
updated_slot.caption(
    f"Updated {updated:%b %d, %I:%M %p} · last {DAYS_BACK} days, refreshes every {CACHE_HOURS} hours"
)

for issue in data.get("errors", []) or []:
    text = issue if isinstance(issue, str) else json.dumps(issue)
    if "exceeds limit of 90 days" in text:
        continue
    st.warning(text)

accts, tx = to_frames(data)
accts = mark_debts(with_home(with_pending_cards(accts, tx)))
if accts.empty or "Balance" not in accts.columns:
    st.info("No accounts came back yet.")
    st.stop()

if st.session_state.get("open_account") and render_account_detail(data, accts, tx):
    st.stop()

asset_rows = accts.loc[~accts.Debt]
debt_rows = accts.loc[accts.Debt]
assets = float(asset_rows.Balance.sum()) if not asset_rows.empty else 0.0
debts = float(-debt_rows.Balance.sum()) if not debt_rows.empty else 0.0
net = assets - debts
spent_30 = 0.0
if not tx.empty:
    recent_out = real_spending(tx)
    recent_out = recent_out[(recent_out.Date > datetime.now() - pd.Timedelta(days=30)) & (recent_out.Amount < 0)]
    spent_30 = -recent_out.Amount.sum()

c1, c2, c3, c4 = st.columns(4)
metric_card(c1, "Net worth", money(net), "Assets minus the cards and the mortgage.")
metric_card(c2, "Assets", money(assets), "Checking, savings, retirement, investments, and the house.")
metric_card(c3, "Debts", money(debts), "Credit cards and the mortgage.")
metric_card(c4, "Spent, 30 days", money(spent_30), "Purchases. Transfers and the 401k are left out.")

render_planning(accts, tx)

st.subheader("Assets")
st.markdown(
    f"<p class='soft'><span class='money'>{html.escape(money(assets))}</span> in checking, savings, retirement, investments, and the house.</p>",
    unsafe_allow_html=True,
)
if asset_rows.empty:
    st.caption("No asset accounts yet.")
else:
    account_cards(asset_rows)

st.subheader("Debts")
st.markdown(
    f"<p class='soft'><span class='money'>{html.escape(money(debts))}</span> owed on credit cards and the mortgage.</p>",
    unsafe_allow_html=True,
)
if debt_rows.empty:
    st.caption("No debt accounts yet.")
else:
    account_cards(debt_rows)

if tx.empty:
    st.info("No transactions in the last 90 days.")
    st.stop()

left, right = st.columns(2)
months = monthly_frame(tx)
with left:
    with st.container(border=True):
        st.subheader("Money in vs. out")
        latest = months.iloc[-1]
        st.markdown(
            (
                f"<p class='soft'>{latest.Month:%B}: "
                f"<span class='money'>{html.escape(money(latest.In))}</span> in · "
                f"<span class='money'>{html.escape(money(latest.Out))}</span> out</p>"
            ),
            unsafe_allow_html=True,
        )
        st.altair_chart(monthly_chart(months), width="stretch")
with right:
    with st.container(border=True):
        st.subheader("Top spending")
        st.caption("Last 30 days of purchases. Transfers and the 401k are left out.")
        rows = spending_list(tx)
        if rows is None:
            st.info("No spending in the last 30 days.")
        else:
            st.markdown(rows, unsafe_allow_html=True)

st.subheader("Transactions")
log = activity_log(tx)
if not log.empty:
    log = log.copy()
    log["Account"] = log["Account"].map(asset_label)
f1, f2 = st.columns([1, 2])
pick = f1.multiselect("Accounts", sorted(log.Account.unique()) if not log.empty else [])
search = f2.text_input("Search description", placeholder="Coffee, rent, paycheck")
view = log
if pick:
    view = view[view.Account.isin(pick)]
if search:
    view = view[view.Description.str.contains(search, case=False, na=False)]

st.caption(f"{len(view):,} transaction{'s' if len(view) != 1 else ''}")
if view.empty:
    st.info("Nothing matches that filter.")
else:
    if st.session_state.get("blur_money"):
        html_table(transaction_show(view), 460)
    else:
        st.dataframe(style_transactions(view), hide_index=True, height=460)
