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
EMERGENCY_MONTHS = 3
ESSENTIALS_NOTE = "3 months of mortgage, groceries, gas, power, water, trash, and phone"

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
_INSURANCE = (
    "geico",
    "allstate",
    "progressive",
    "state farm",
    "liberty mutual",
    "nationwide",
    "usaa",
    "travelers",
    "lemonade",
    "safeco",
    "insurance",
    "ins prem",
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


def is_insurance(description):
    text = str(description).lower()
    return any(marker in text for marker in _INSURANCE)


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


def age_from_birth_year(birth_year, today):
    if not birth_year:
        return None
    birthday = datetime(int(birth_year), 7, 1)
    return today.year - birthday.year - ((today.month, today.day) < (birthday.month, birthday.day))


def split_retirement_contributions(rows):
    """Split 401k deposits into personal and employer amounts.

    On a contribution day each fund is bought twice, and the larger buy is
    five times the smaller one. The smaller buy is the employer deposit.
    """
    personal = 0.0
    employer = 0.0
    by_day = {}
    for when, amount, description in rows:
        if amount <= 0:
            continue
        by_day.setdefault(when.date(), {}).setdefault(str(description), []).append(float(amount))
    for funds in by_day.values():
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
            personal += day_personal
            employer += day_employer
    return personal, employer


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


def build_snapshot(accts, tx, birth_year, today, days=90):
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
    property_tax = 0.0
    mortgage_payments = []
    other_essential = 0.0
    insurance_paid = []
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
                property_tax += -amount
                continue
            if is_card_payment(description) or is_internal_transfer(description):
                continue
            if amount < 0:
                spent = -amount
                if is_insurance(description):
                    insurance_paid.append(spent)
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

    # Home and auto premiums are paid once a year, so reserve the bills themselves.
    insurance_annual = sum(insurance_paid)

    emergency_reserve = essential_monthly * EMERGENCY_MONTHS
    if insurance_annual:
        insurance_note = "Nationwide home and auto premiums in this window"
    else:
        insurance_note = "August Nationwide bills are outside this 90-day feed"
    earmarks = [
        ("Emergency reserve", emergency_reserve, ESSENTIALS_NOTE),
        ("Property tax", property_tax, "Last county payment in this window" if property_tax else "No county tax payment in this window"),
        ("Insurance", insurance_annual, insurance_note),
    ]
    reserved = sum(amount for _, amount, _ in earmarks)
    unallocated = cash - reserved
    runway = (unallocated / essential_monthly) if essential_monthly and unallocated > 0 else 0.0

    personal, employer = split_retirement_contributions(contribution_rows)
    scale = 365.0 / days
    personal_year = personal * scale
    employer_year = employer * scale
    payroll_year = payroll * scale
    savings_base = payroll + personal
    savings_rate = (personal / savings_base) if savings_base else None

    age = age_from_birth_year(birth_year, today)
    annual_contribution = personal_year + employer_year
    projections = []
    for target in RETIREMENT_AGES:
        if age is None:
            projections.append({"age": target, "value": None, "years": None})
            continue
        years = target - age
        projections.append({
            "age": target,
            "years": years,
            "value": future_value(retirement, annual_contribution, years),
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
        "age": age,
        "projections": projections,
        "real_return": REAL_RETURN,
    }
