"""The circle's shared costs, kept in the same graph as the medicines.

Caring for one person is paid for by several: one sibling fronts the lab bill, another the nurse, a third the
auto to the clinic. Left alone it turns into a quiet tally nobody says out loud. This keeps that tally honest.

  (:Expense {id, desc, amount, paid_by, shares, status, by, created, approved_by, approved_at})-[:PAID_BY]->(:Person)
  (:Expense)-[:APPROVED_BY]->(:Person)                                                            once a second carer approves it
  (:Payment {id, amount, status, by, created, approved_by, approved_at})-[:FROM]->(:Person), -[:TO]->(:Person)

Two rules live in code, never in a model:

* money is whole **paise** — every amount is an integer, so no rounding error ever creeps in;
* nothing counts until a *second* person approves it. Nobody approves their own expense, and a settle-up payment
  is confirmed by the carer who was paid, not the one who paid. A proposal sits as `pending` until then.

Nothing here is advice and nothing here moves money. It records what the family says was spent, splits it by the
shares they agreed, and works out the fewest transfers that make everyone square. The carers settle up themselves.
"""
from __future__ import annotations

import json
from typing import Optional

from .db import new_id, norm, now_ms
from .textcheck import fit

# ---------------------------------------------------------------- pure money maths (no graph, no I/O: unit-tested on its own)

MAX_PAISE = 1_000_000_000_00          # ₹1,000 crore — a wall against a typo, not a real limit


def split(amount: int, shares: dict[str, int]) -> dict[str, int]:
    """Divide `amount` paise between members by weight. The parts always add back to `amount` exactly: any paise left
    over by integer division go one each to the largest fractional remainders, ties broken by listing order, so the
    answer is the same every time and never depends on a float."""
    if not shares:
        raise ValueError("there is nobody to split this between")
    if any(not isinstance(w, int) or w <= 0 for w in shares.values()):
        raise ValueError("every share must be a whole number above zero")
    total = sum(shares.values())
    base = {m: amount * w // total for m, w in shares.items()}
    leftover = amount - sum(base.values())
    order = sorted(shares, key=lambda m: (-((amount * shares[m]) % total), list(shares).index(m)))
    for m in order[:leftover]:
        base[m] += 1
    return base


def balances(members: list[str], expenses: list[dict], payments: list[dict]) -> dict[str, int]:
    """Net paise per member. Positive: the circle owes them. Negative: they owe the circle. Pending items are not
    counted — only what a second carer has approved moves a balance."""
    bal = {m: 0 for m in members}
    for e in expenses:
        payer = e["paid_by"]
        bal[payer] = bal.get(payer, 0) + e["amount"]
        for m, part in split(e["amount"], e["shares"]).items():
            bal[m] = bal.get(m, 0) - part
    for p in payments:
        bal[p["frm"]] = bal.get(p["frm"], 0) + p["amount"]
        bal[p["to"]] = bal.get(p["to"], 0) - p["amount"]
    return bal


def settle_up(bal: dict[str, int]) -> list[dict]:
    """The fewest transfers that zero every balance: match the biggest debtor to the biggest creditor, repeat. Returns
    a list of {frm, to, amount} in paise. Deterministic — ties broken by name — so the plan never jumps around."""
    debtors = sorted(([-v, m] for m, v in bal.items() if v < 0), key=lambda x: (-x[0], x[1]))
    creditors = sorted(([v, m] for m, v in bal.items() if v > 0), key=lambda x: (-x[0], x[1]))
    out: list[dict] = []
    i = j = 0
    while i < len(debtors) and j < len(creditors):
        pay = min(debtors[i][0], creditors[j][0])
        out.append({"frm": debtors[i][1], "to": creditors[j][1], "amount": pay})
        debtors[i][0] -= pay
        creditors[j][0] -= pay
        if debtors[i][0] == 0:
            i += 1
        if creditors[j][0] == 0:
            j += 1
    return out


def _amount(a) -> int:
    if isinstance(a, bool) or not isinstance(a, int):
        raise ValueError("an amount is a whole number of paise")
    if a <= 0:
        raise ValueError("an amount must be more than zero")
    if a > MAX_PAISE:
        raise ValueError("that amount is too large")
    return a


class CareLedgerMixin:
    # ------------------------------------------------------------------ helpers
    async def _carers(self) -> list[str]:
        rows = await self._q("MATCH (p:Person {role:'carer'}) RETURN p.id ORDER BY p.id", scope="read")
        return [r[0] for r in rows]

    async def _a_carer(self, name: str, carers: Optional[list[str]] = None) -> str:
        """Resolve a name to a carer in this circle, or refuse it. The payer and everyone a cost is split between must
        be a carer; the person cared for is never in the ledger."""
        who = norm(name)
        carers = carers if carers is not None else await self._carers()
        if who not in carers:
            raise ValueError(f"{name!r} is not a carer in this circle")
        return who

    # ------------------------------------------------------------------ expenses
    async def care_cost_add(self, desc: str, amount: int, paid_by: str, shares: Optional[dict] = None) -> dict:
        """Propose a shared cost: what it was for, how many paise, who paid, and how it splits (equally by default, or
        weighted, e.g. {"priya": 2, "rahul": 1}). It is recorded as pending and changes no balance until another carer
        approves it. amount is whole paise, so ₹2,400 is 240000."""
        desc = fit(desc, 80, "what it was for") or "Expense"
        amount = _amount(amount)
        await self._q("MERGE (me:Person {id:$me}) ON CREATE SET me.role='carer'", {"me": norm(self.agent)})     # the carer logging a cost is one
        carers = await self._carers()
        payer = await self._a_carer(paid_by, carers)
        weights = {m: 1 for m in carers} if not shares else {await self._a_carer(m, carers): int(w) for m, w in shares.items()}
        split(amount, weights)                               # validates the weights before anything is written
        cid = norm(new_id("cost"))
        await self._q(
            """MERGE (payer:Person {id:$payer}) ON CREATE SET payer.role='carer'
               CREATE (e:Expense {id:$id, desc:$d, amount:$amt, paid_by:$payer, shares:$sh, status:'pending', by:$by, created:$c})-[:PAID_BY]->(payer)""",
            {"id": cid, "d": desc, "amt": amount, "payer": payer, "sh": json.dumps(weights), "by": norm(self.agent), "c": now_ms()})
        return {"id": cid, "status": "pending"}

    async def care_cost_approve(self, cost_id: str) -> dict:
        """Approve a pending cost so it counts. The approver is whoever is signed in, and they cannot be the person who
        paid — a cost always needs a second carer. Approving an already-settled cost, or your own, is refused."""
        me = norm(self.agent)
        await self._a_carer(me)
        rows = await self._q("MATCH (e:Expense {id:$id}) RETURN e.status, e.paid_by", {"id": norm(cost_id)}, scope="read")
        if not rows:
            raise KeyError(cost_id)
        status, paid_by = rows[0]
        if status != "pending":
            raise ValueError(f"this cost is already {status}")
        if norm(paid_by) == me:
            raise ValueError("nobody approves their own expense — another carer has to")
        await self._q(
            """MATCH (e:Expense {id:$id}) MERGE (a:Person {id:$me}) ON CREATE SET a.role='carer'
               SET e.status='approved', e.approved_by=$me, e.approved_at=$t MERGE (e)-[:APPROVED_BY]->(a)""",
            {"id": norm(cost_id), "me": me, "t": now_ms()})
        return {"id": norm(cost_id), "status": "approved", "approved_by": me}

    async def care_cost_reject(self, cost_id: str) -> dict:
        """Drop a pending cost (a wrong amount, a duplicate, or the payer withdrawing it). It stays on record as
        rejected and never touches a balance."""
        me = norm(self.agent)
        rows = await self._q("MATCH (e:Expense {id:$id}) WHERE e.status='pending' SET e.status='rejected', e.approved_by=$me, e.approved_at=$t RETURN e.id",
                             {"id": norm(cost_id), "me": me, "t": now_ms()})
        if not rows:
            raise KeyError(cost_id)
        return {"id": norm(cost_id), "status": "rejected"}

    # ------------------------------------------------------------------ settle-up payments
    async def care_payment_add(self, frm: str, to: str, amount: int) -> dict:
        """Record that one carer handed another money to settle up. Pending until the carer who was paid confirms it."""
        await self._q("MERGE (me:Person {id:$me}) ON CREATE SET me.role='carer'", {"me": norm(self.agent)})
        carers = await self._carers()
        a, b = await self._a_carer(frm, carers), await self._a_carer(to, carers)
        if a == b:
            raise ValueError("a payment goes from one carer to another")
        amount = _amount(amount)
        pid = norm(new_id("pay"))
        await self._q(
            """MERGE (f:Person {id:$a}) ON CREATE SET f.role='carer' MERGE (t:Person {id:$b}) ON CREATE SET t.role='carer'
               CREATE (p:Payment {id:$id, amount:$amt, frm:$a, to:$b, status:'pending', by:$by, created:$c})
               CREATE (p)-[:FROM]->(f) CREATE (p)-[:TO]->(t)""",
            {"id": pid, "amt": amount, "a": a, "b": b, "by": norm(self.agent), "c": now_ms()})
        return {"id": pid, "status": "pending"}

    async def care_payment_approve(self, payment_id: str) -> dict:
        """Confirm a settle-up payment. The carer who was paid confirms it — not the one who paid — so money only
        clears off the books once the person who received it says it arrived."""
        me = norm(self.agent)
        await self._a_carer(me)
        rows = await self._q("MATCH (p:Payment {id:$id}) RETURN p.status, p.frm, p.to", {"id": norm(payment_id)}, scope="read")
        if not rows:
            raise KeyError(payment_id)
        status, frm, to = rows[0]
        if status != "pending":
            raise ValueError(f"this payment is already {status}")
        if norm(frm) == me:
            raise ValueError("the carer who paid cannot confirm their own payment")
        if norm(to) != me:
            raise ValueError("only the carer who was paid can confirm this payment")
        await self._q(
            """MATCH (p:Payment {id:$id}) MERGE (a:Person {id:$me}) ON CREATE SET a.role='carer'
               SET p.status='approved', p.approved_by=$me, p.approved_at=$t MERGE (p)-[:APPROVED_BY]->(a)""",
            {"id": norm(payment_id), "me": me, "t": now_ms()})
        return {"id": norm(payment_id), "status": "approved"}

    # ------------------------------------------------------------------ the one read the Costs view uses
    async def care_ledger(self) -> dict:
        """The whole shared-costs picture at once: the carers, each one's balance, the fewest transfers that square
        everyone, what is still waiting on a second carer, and the history. Amounts are paise. Nothing here is advice."""
        carers = await self._carers()
        erows = await self._q("MATCH (e:Expense) RETURN e.id, e.desc, e.amount, e.paid_by, e.shares, e.status, e.by, e.created, e.approved_by ORDER BY e.created", scope="read")
        prows = await self._q("MATCH (p:Payment) RETURN p.id, p.amount, p.frm, p.to, p.status, p.by, p.created, p.approved_by ORDER BY p.created", scope="read")
        expenses = [dict(id=r[0], desc=r[1], amount=r[2], paid_by=r[3], shares=json.loads(r[4] or "{}"), status=r[5], by=r[6], created=r[7], approved_by=r[8]) for r in erows]
        payments = [dict(id=r[0], amount=r[1], frm=r[2], to=r[3], status=r[4], by=r[5], created=r[6], approved_by=r[7]) for r in prows]
        members = sorted(set(carers) | {e["paid_by"] for e in expenses} | {p["frm"] for p in payments} | {p["to"] for p in payments})
        ok_e = [e for e in expenses if e["status"] == "approved"]
        ok_p = [p for p in payments if p["status"] == "approved"]
        bal = balances(members, ok_e, ok_p)
        pending = ([{**e, "owed": split(e["amount"], e["shares"]), "kind": "expense"} for e in expenses if e["status"] == "pending"]
                   + [{**p, "kind": "payment"} for p in payments if p["status"] == "pending"])
        pending.sort(key=lambda x: x["created"])
        history = sorted([{**e, "kind": "expense"} for e in ok_e] + [{**p, "kind": "payment"} for p in ok_p], key=lambda x: -(x.get("approved_at") or x["created"]))
        return {
            "you": norm(self.agent),
            "members": members,
            "balances": [{"member": m, "net": bal.get(m, 0)} for m in members],
            "settle": settle_up(bal),
            "pending": pending,
            "history": history,
            "note": "Shared costs, as the carers record them. Amounts are what the family entered; nothing here is advice and nothing moves money.",
        }
