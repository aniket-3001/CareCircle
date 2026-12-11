"""The shared-costs ledger: the split/settle maths add up to the paise, and nothing counts until a second carer
approves it. The maths are tested on their own (no graph); the approval gate and the ledger view go through a circle."""
import pytest

from conftest import tid
from graphmem import ops
from graphmem.care_ledger import balances, settle_up, split


# ---------------------------------------------------------------- the maths (no database)

def test_an_equal_split_adds_back_to_the_whole_amount():
    parts = split(100, {"a": 1, "b": 1, "c": 1})
    assert sum(parts.values()) == 100                       # not 99: the leftover paisa is placed, not dropped
    assert sorted(parts.values()) == [33, 33, 34]


def test_leftover_paise_are_deterministic_not_random():
    # 10 paise, three ways: whoever is listed first takes the extra, every time
    assert split(10, {"a": 1, "b": 1, "c": 1}) == split(10, {"a": 1, "b": 1, "c": 1})
    assert sum(split(10, {"a": 1, "b": 1, "c": 1}).values()) == 10


def test_a_weighted_split_follows_the_weights():
    assert split(1000, {"priya": 2, "rahul": 1, "ankit": 1}) == {"priya": 500, "rahul": 250, "ankit": 250}


@pytest.mark.parametrize("bad", [{}, {"a": 0}, {"a": -1}, {"a": 1.5}])
def test_a_bad_set_of_shares_is_refused(bad):
    with pytest.raises(ValueError):
        split(100, bad)


def test_a_payer_is_owed_what_the_others_consume():
    # Ankit paid 300 for lab tests, split three ways: the other two owe him 100 each
    bal = balances(["ankit", "priya", "rahul"],
                   [{"paid_by": "ankit", "amount": 300, "shares": {"ankit": 1, "priya": 1, "rahul": 1}}], [])
    assert bal == {"ankit": 200, "priya": -100, "rahul": -100}


def test_settle_up_clears_everyone_in_the_fewest_transfers():
    bal = {"ankit": 200, "priya": -100, "rahul": -100}
    transfers = settle_up(bal)
    assert len(transfers) == 2
    assert all(t["to"] == "ankit" for t in transfers)
    # applying the transfers leaves everyone square
    after = dict(bal)
    for t in transfers:
        after[t["frm"]] += t["amount"]
        after[t["to"]] -= t["amount"]
    assert set(after.values()) == {0}


def test_a_recorded_settle_up_payment_moves_the_balance_back():
    bal = balances(["ankit", "priya"],
                   [{"paid_by": "ankit", "amount": 200, "shares": {"ankit": 1, "priya": 1}}],
                   [{"frm": "priya", "to": "ankit", "amount": 100}])
    assert bal == {"ankit": 0, "priya": 0}


# ---------------------------------------------------------------- the approval gate (through a circle)

async def _circle_with_two_carers(gm, slug):
    """A circle where 'ankit' and 'priya' have both acted, so both are carers."""
    t = tid(gm, slug)
    for who in (f"{slug}-ankit", f"{slug}-priya"):
        await gm.grant(who, t, ("read", "write", "admin"))
    # each records something so a Person{role:carer} node exists for them
    await gm.open(f"{slug}-ankit", t).care_record("ma", "metformin", dose_text="500 mg", freq_text="daily", source_type="typed")
    await gm.open(f"{slug}-priya", t).care_record("ma", "aspirin", dose_text="75 mg", freq_text="daily", source_type="typed")
    return t


async def test_a_cost_is_pending_until_a_second_carer_approves_it(gm):
    t = await _circle_with_two_carers(gm, "lg1")
    ankit, priya = gm.open("lg1-ankit", t), gm.open("lg1-priya", t)

    cost = await ankit.care_cost_add("lab tests", 240000, f"lg1-ankit")        # ₹2,400 in paise
    assert cost["status"] == "pending"

    # nothing counts yet: ankit is not yet owed anything
    before = {b["member"]: b["net"] for b in (await ankit.care_ledger())["balances"]}
    assert before.get("lg1-ankit", 0) == 0

    # the payer cannot approve their own expense
    with pytest.raises(ValueError, match="own expense"):
        await ankit.care_cost_approve(cost["id"])

    # a different carer can
    await priya.care_cost_approve(cost["id"])
    after = {b["member"]: b["net"] for b in (await ankit.care_ledger())["balances"]}
    assert after["lg1-ankit"] == 120000 and after["lg1-priya"] == -120000         # split two ways, priya owes half


async def test_approving_a_cost_twice_is_refused(gm):
    t = await _circle_with_two_carers(gm, "lg2")
    ankit, priya = gm.open("lg2-ankit", t), gm.open("lg2-priya", t)
    cost = await ankit.care_cost_add("auto to clinic", 20000, f"lg2-ankit")
    await priya.care_cost_approve(cost["id"])
    with pytest.raises(ValueError, match="already approved"):
        await priya.care_cost_approve(cost["id"])


async def test_a_settle_up_payment_is_confirmed_by_the_carer_who_was_paid(gm):
    t = await _circle_with_two_carers(gm, "lg3")
    ankit, priya = gm.open("lg3-ankit", t), gm.open("lg3-priya", t)
    pay = await priya.care_payment_add(f"lg3-priya", f"lg3-ankit", 50000)           # priya says she paid ankit ₹500
    with pytest.raises(ValueError, match="who paid cannot confirm"):
        await priya.care_payment_approve(pay["id"])                       # the sender can't confirm their own
    await ankit.care_payment_approve(pay["id"])                           # the one who was paid confirms
    hist = (await ankit.care_ledger())["history"]
    assert any(h["kind"] == "payment" and h["status"] == "approved" for h in hist)


async def test_a_cost_cannot_name_a_payer_who_is_not_a_carer(gm):
    t = await _circle_with_two_carers(gm, "lg4")
    with pytest.raises(ValueError, match="not a carer"):
        await gm.open("lg4-ankit", t).care_cost_add("nurse", 100000, "a stranger")


async def test_a_read_only_key_cannot_record_a_cost(gm):
    t = await _circle_with_two_carers(gm, "lg5")
    await gm.grant("lg5-ro", t, ("read",))
    from graphmem.policy import PermissionDenied
    with pytest.raises(PermissionDenied):
        await ops.invoke(gm, "lg5-ro", t, "care_cost_add", {"desc": "x", "amount": 1000, "paid_by": "lg5-ankit"})
