"""Internal transfers between own accounts must not inflate cashflow in/out."""

import uuid
from datetime import date
from decimal import Decimal

from app.modules.reports.router import _internal_transfer_ids

A = uuid.uuid4()  # account A
B = uuid.uuid4()  # account B


def _row(account, day, amount):
    return (uuid.uuid4(), account, date(2026, 6, day), Decimal(str(amount)))


def test_pairs_opposite_legs_across_accounts():
    out_leg = _row(A, 10, "-500.00")
    in_leg = _row(B, 11, "500.00")  # next day, other account, same amount
    ids = _internal_transfer_ids([out_leg, in_leg])
    assert ids == {out_leg[0], in_leg[0]}


def test_same_account_is_not_a_transfer():
    out_leg = _row(A, 10, "-500.00")
    in_leg = _row(A, 10, "500.00")  # same account -> not a transfer
    assert _internal_transfer_ids([out_leg, in_leg]) == set()


def test_far_apart_dates_not_paired():
    out_leg = _row(A, 1, "-500.00")
    in_leg = _row(B, 20, "500.00")  # 19 days apart
    assert _internal_transfer_ids([out_leg, in_leg]) == set()


def test_real_income_and_expense_survive():
    salary = _row(A, 5, "1500.00")
    rent = _row(A, 6, "-900.00")  # different amounts, no pairing
    ids = _internal_transfer_ids([salary, rent])
    assert ids == set()


def test_one_inflow_pairs_only_one_outflow():
    out1 = _row(A, 10, "-200.00")
    out2 = _row(A, 10, "-200.00")
    in1 = _row(B, 10, "200.00")  # a single inflow cannot cancel two outflows
    ids = _internal_transfer_ids([out1, out2, in1])
    assert len(ids) == 2  # exactly one pair
    assert in1[0] in ids
