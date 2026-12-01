"""Planning metrics for JoeMoney.

Figures come from the linked accounts and the last 90 days of posted
activity. Retirement balances are shown in today's dollars.
"""

import re
from datetime import datetime

import pandas as pd

NOMINAL_RETURN = 0.07
INFLATION = 0.025
REAL_RETURN = (1 + NOMINAL_RETURN) / (1 + INFLATION) - 1
RETIREMENT_AGES = (55, 60, 62, 65)
EMERGENCY_RESERVE = 15000.0
EMERGENCY_NOTE = "Base savings in the Amex high-yield savings"
DEFERRAL_RATE = 0.15
SALE_COST_RATE = 0.07
ROTH_LIMIT = 7500.0
ROTH_CATCHUP = 8600.0
CHASE_GOAL = 10000.0
CHASE_START = datetime(2026, 11, 6)
ROOF_LOW = 10000.0
ROOF_HIGH = 11000.0

_GAMBLE = (
    "courtside",
    "fd predicts",
    "draftkings",
    "draft kings",
    "fanduel",
    "fan duel",
    "betmgm",
    "caesars sports",
    "prizepick",
    "underdog",
    "sportsbook",
    "sptsbk",
    "casino",
    "gamingfunds",
    "bovada",
    "bet365",
    "espn bet",
    "pointsbet",
)
_UNUSUAL = ("colonoscopy", "endoscopy", "colon prep", "gastro", "anesthesia", "wellstar")
_CARD_PAYMENT = (
    "payment thank you",
    "ccpymt",
    "credit crd",
    "credit card payment",
    "payment to chase card",
    "online payment thank you",
    "online ach payment",
)
_ESSENTIAL = (
    "kroger",
    "publix",
    "costco",
    "walmart",
    "wm super",
    "georgia natural",
    "cobb emc",
    "utility",
    "verizon",
    "trash",
)
def _row_text(row):
    return f"{row.Institution} {row.Account}".lower()


def _account_id(row):
    return str(getattr(row, "Id", "") or "")


def is_house(row):
    return _account_id(row) == "manual-house"


def is_mortgage_account(row):
    if _account_id(row) == "manual-mortgage":
        return True
    text = _row_text(row)
    return "mortgage" in text or "rocket" in text


def is_card(row):
    if is_mortgage_account(row) or is_house(row):
        return False
    text = _row_text(row)
    if "savings" in text or "debit" in text:
        return False
    return any(word in text for word in ("credit card", "visa", "mastercard", "card"))


def is_retirement_account(row):
    text = _row_text(row)
    return any(word in text for word in ("justworks", "empower", "401", "roth", "ira", "retirement"))


def is_taxable_account(row):
    if is_retirement_account(row) or is_house(row) or is_card(row) or is_mortgage_account(row):
        return False
    text = _row_text(row)
    return any(word in text for word in ("merrill", "cma", "brokerage"))


def is_cash_account(row):
    if is_retirement_account(row) or is_taxable_account(row) or is_house(row) or is_card(row) or is_mortgage_account(row):
        return False
    text = _row_text(row)
    return any(word in text for word in ("checking", "savings", "banking"))


def is_hysa(row):
    return "high yield" in _row_text(row)


def is_roth_account(row):
    return "roth" in _row_text(row)


def is_chase_checking(institution, account):
    text = f"{institution} {account}".lower()
    return "chase" in text and "checking" in text and "card" not in text


def is_gambling(description):
    text = str(description).lower()
    if "fanatics" in text:
        return False
    return any(marker in text for marker in _GAMBLE)


def is_unusual(description):
    text = str(description).lower()
    return any(marker in text for marker in _UNUSUAL)


def is_property_tax(description):
    text = str(description).lower()
    return "county" in text and any(marker in text for marker in ("epayment", "property", "tax"))


def is_card_payment(description):
    text = str(description).lower()
    return any(marker in text for marker in _CARD_PAYMENT)


def is_internal_transfer(description):
    text = str(description).lower()
    if "gaming" in text:
        return False
    return "transfer" in text or "dda to dda" in text or "cashout" in text


def is_refund(description):
    text = str(description).lower()
    return any(marker in text for marker in ("refund", "reimburse", "rebate"))


def is_mortgage_payment(description):
    text = str(description).lower()
    return "rocket mortgage" in text or "mortgage loan" in text


def is_essential(description):
    text = str(description).lower()
    if is_mortgage_payment(text):
        return True
    if re.search(r"\bqt\b", text) or "quiktrip" in text:
        return True
    if re.search(r"\batt\b", text) or text.startswith("att"):
        return True
    return any(marker in text for marker in _ESSENTIAL)


def is_payroll(description):
    return "payroll" in str(description).lower()


def is_401k_account(institution, account):
    text = f"{institution} {account}".lower()
    return "justworks" in text or "401" in text


def future_value(balance, annual_contribution, years, rate=REAL_RETURN):
    years = max(0, float(years))
    if years == 0:
        return float(balance)
    grown = float(balance) * (1 + rate) ** years
    if rate == 0:
        return grown + float(annual_contribution) * years
    return grown + float(annual_contribution) * ((1 + rate) ** years - 1) / rate


def deposits_at_start(annual, years, rate=REAL_RETURN):
    """Future value of a deposit made at the start of each year."""
    years = max(0, float(years))
    if years == 0 or not annual:
        return 0.0
    if rate == 0:
        return float(annual) * years
    return float(annual) * (1 + rate) * ((1 + rate) ** years - 1) / rate


def age_from_birth_year(birth_year, today, month=8, day=24):
    if not birth_year:
        return None
    birthday = datetime(int(birth_year), int(month), int(day))
    return today.year - birthday.year - ((today.month, today.day) < (birthday.month, birthday.day))


def years_until_birthday(birth_year, target_age, today, month=8, day=24):
    """Years from today until the August birthday in the year this age is reached."""
    when = datetime(int(birth_year) + int(target_age), int(month), int(day))
    return (when - today).total_seconds() / (365.25 * 24 * 3600)


def contribution_days(rows):
    """Split each 401k deposit day into personal and employer amounts.

    On a contribution day each fund is bought twice, and the larger buy is
    five times the smaller one. The smaller buy is the employer deposit.
    """
    by_day = {}
    for when, amount, description in rows:
        if amount <= 0:
            continue
        by_day.setdefault(when.date(), {}).setdefault(str(description), []).append(float(amount))
    days = []
    for day, funds in by_day.items():
        day_personal = 0.0
        day_employer = 0.0
        for amounts in funds.values():
            positive = sorted((value for value in amounts if value > 0), reverse=True)
            if len(positive) >= 2 and positive[1] and 3 <= positive[0] / positive[1] <= 8:
                day_personal += positive[0]
                day_employer += positive[1]
                day_personal += sum(positive[2:])
            else:
                day_personal += sum(positive)
        if day_personal + day_employer >= 200:
            days.append((day, day_personal, day_employer))
    return days


def split_retirement_contributions(rows):
    personal = 0.0
    employer = 0.0
    for _, day_personal, day_employer in contribution_days(rows):
        personal += day_personal
        employer += day_employer
    return personal, employer


def _median(values):
    ordered = sorted(values)
    if not ordered:
        return None
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def pays_per_year(dates):
    ordered = sorted(set(dates))
    if len(ordered) < 2:
        return 26
    gaps = [(b - a).days for a, b in zip(ordered, ordered[1:])]
    gap = _median(gaps)
    if 12 <= gap <= 16:
        return 26
    if 6 <= gap <= 8:
        return 52
    if 28 <= gap <= 32:
        return 12
    return max(1, round(365 / gap))


def roth_annual_limit(age):
    if age is not None and age >= 50:
        return ROTH_CATCHUP
    return ROTH_LIMIT


def _sum_balance(accts, predicate):
    if accts.empty:
        return 0.0
    picked = accts[accts.apply(predicate, axis=1)]
    if picked.empty:
        return 0.0
    return float(picked.Balance.sum())


def _window(tx, today, days):
    if tx is None or tx.empty:
        return tx.iloc[0:0] if tx is not None else tx
    start = today - pd.Timedelta(days=days)
    posted = tx.loc[~tx.Pending.astype(bool)]
    return posted.loc[posted.Date > start]


def build_snapshot(accts, tx, birth_year, today, days=90, birth_month=8, birth_day=24):
    cash = _sum_balance(accts, is_cash_account)
    taxable = _sum_balance(accts, is_taxable_account)
    retirement = _sum_balance(accts, is_retirement_account)
    card_balance = _sum_balance(accts, is_card)
    consumer_debt = max(0.0, -card_balance)
    liquid = cash + taxable - consumer_debt
    investable = cash + taxable + retirement - consumer_debt

    window = _window(tx, today, days)
    true_spend = 0.0
    unusual = 0.0
    unusual_names = []
    refunds = 0.0
    buy_ins = 0.0
    payouts = 0.0
    mortgage_payments = []
    other_essential = 0.0
    payroll = 0.0
    contribution_rows = []

    if window is not None and not window.empty:
        for row in window.itertuples(index=False):
            description = str(row.Description)
            amount = float(row.Amount)
            retirement_acct = is_401k_account(row.Institution, row.Account)
            investment_acct = is_retirement_account(row) or "merrill" in f"{row.Institution} {row.Account}".lower()
            if retirement_acct:
                contribution_rows.append((row.Date, amount, description))
            if amount > 0 and is_payroll(description) and not investment_acct:
                payroll += amount
            if investment_acct or is_mortgage_account(row):
                continue
            if is_gambling(description):
                if amount < 0:
                    buy_ins += -amount
                elif amount > 0:
                    payouts += amount
                continue
            if is_property_tax(description) and amount < 0:
                continue
            if is_card_payment(description) or is_internal_transfer(description):
                continue
            if amount < 0:
                spent = -amount
                if is_mortgage_payment(description):
                    mortgage_payments.append(spent)
                elif is_essential(description):
                    other_essential += spent
                true_spend += spent
                if is_unusual(description):
                    unusual += spent
                    if description not in unusual_names:
                        unusual_names.append(description)
            elif amount > 0 and is_refund(description):
                refunds += amount

    true_spend = max(0.0, true_spend - refunds)
    normalized = max(0.0, true_spend - unusual)
    months = days / 30.0
    true_monthly = true_spend / months
    normalized_monthly = normalized / months

    if mortgage_payments:
        ordered = sorted(mortgage_payments)
        mortgage_monthly = ordered[len(ordered) // 2]
    else:
        mortgage_monthly = 0.0
    essential_monthly = mortgage_monthly + (other_essential / months)

    hysa = _sum_balance(accts, is_hysa)
    escrow = max(0.0, hysa - EMERGENCY_RESERVE)
    if hysa:
        escrow_note = "High-yield savings above the $15,000 base"
    else:
        escrow_note = "No high-yield savings account linked"
    earmarks = [
        ("Emergency reserve", EMERGENCY_RESERVE, EMERGENCY_NOTE),
        ("Tax and insurance", escrow, escrow_note),
    ]
    reserved = sum(amount for _, amount, _ in earmarks)
    unallocated = cash - reserved
    runway = (unallocated / essential_monthly) if essential_monthly and unallocated > 0 else 0.0

    pay_days = contribution_days(contribution_rows)
    personal = sum(amount for _, amount, _ in pay_days)
    employer = sum(match for _, _, match in pay_days)
    scale = 365.0 / days
    personal_year = personal * scale
    employer_year = employer * scale
    payroll_year = payroll * scale
    matched = [amount for _, amount, match in pay_days if match > 0]
    regular_deferral = _median(matched)
    gross_year = None
    if regular_deferral and DEFERRAL_RATE:
        gross_year = (regular_deferral / DEFERRAL_RATE) * pays_per_year(day for day, _, _ in pay_days)
    savings_rate = (personal_year / gross_year) if gross_year else None

    house = _sum_balance(accts, is_house)
    mortgage_owed = max(0.0, -_sum_balance(accts, is_mortgage_account))
    if house > 0:
        home_equity = house - mortgage_owed
        net_sale_proceeds = house * (1 - SALE_COST_RATE) - mortgage_owed
    else:
        home_equity = None
        net_sale_proceeds = None

    chase_qualified = 0.0
    if tx is not None and not tx.empty:
        for row in tx.itertuples(index=False):
            if bool(getattr(row, "Pending", False)):
                continue
            if row.Date < CHASE_START:
                continue
            if not is_chase_checking(row.Institution, row.Account):
                continue
            if float(row.Amount) > 0 and is_payroll(row.Description):
                chase_qualified += float(row.Amount)

    age = age_from_birth_year(birth_year, today, birth_month, birth_day)
    roth_annual = roth_annual_limit(age)
    payroll_contribution = personal_year + employer_year
    projections = []
    for target in RETIREMENT_AGES:
        if age is None:
            projections.append({"age": target, "value": None, "years": None})
            continue
        years = years_until_birthday(birth_year, target, today, birth_month, birth_day)
        projections.append({
            "age": target,
            "years": years,
            "value": future_value(retirement, payroll_contribution, years) + deposits_at_start(roth_annual, years),
        })

    return {
        "cash": cash,
        "taxable": taxable,
        "retirement": retirement,
        "consumer_debt": consumer_debt,
        "liquid": liquid,
        "investable": investable,
        "true_monthly": true_monthly,
        "normalized_monthly": normalized_monthly,
        "unusual": unusual,
        "unusual_names": unusual_names,
        "refunds": refunds,
        "buy_ins": buy_ins,
        "payouts": payouts,
        "gambling_net": buy_ins - payouts,
        "essential_monthly": essential_monthly,
        "mortgage_monthly": mortgage_monthly,
        "earmarks": earmarks,
        "reserved": reserved,
        "unallocated": unallocated,
        "runway": runway,
        "personal_year": personal_year,
        "employer_year": employer_year,
        "payroll_year": payroll_year,
        "savings_rate": savings_rate,
        "gross_year": gross_year,
        "age": age,
        "projections": projections,
        "real_return": REAL_RETURN,
        "hysa": hysa,
        "house": house,
        "mortgage_owed": mortgage_owed,
        "home_equity": home_equity,
        "net_sale_proceeds": net_sale_proceeds,
        "sale_cost_rate": SALE_COST_RATE,
        "chase_qualified": chase_qualified,
        "chase_goal": CHASE_GOAL,
        "chase_remaining": max(0.0, CHASE_GOAL - chase_qualified),
        "roof_low": ROOF_LOW,
        "roof_high": ROOF_HIGH,
        "roth_annual": roth_annual,
        "roth_balance": _sum_balance(accts, is_roth_account),
    }
