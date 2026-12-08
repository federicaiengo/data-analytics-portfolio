#!/usr/bin/env python3
"""Independent synthetic scale/reconciliation experiment; no historical inputs.

Compare the existing SQL report with an independently calculated Python oracle
and a separate claim-grain SQL join. Not a performance or historical KPI claim.
"""
from collections import defaultdict
from contextlib import closing
import hashlib
import json
import sqlite3
import unittest

import synthetic_relational_benchmark as base

SIZES = (128, 4096, 32768)
MAX_ROWS = 100000
# Only widen the synthetic claim key contract; dimensions retain existing schema.
SCHEMA = base.SCHEMA.replace("SYN-C-[0-9][0-9][0-9]", "SYN-C-[0-9][0-9][0-9][0-9][0-9][0-9]")

def fixture(n):
    if type(n) is not int or not 1 <= n <= MAX_ROWS:
        raise ValueError("Synthetic row count outside supported range")
    agents = [(f"SYN-A-{i:02}", ("North","South","West")[(i-1)%3]) for i in range(1,65)]
    vendors = [(f"SYN-V-{i:02}", ("Repair","Assessment")[(i-1)%2]) for i in range(1,33)]
    claims = []
    amounts = (0, 1, 12000, 12000, 49999, 50000, 50001, 80000)
    for i in range(n):
        claims.append((f"SYN-C-{i+1:06}", agents[(i*17)%63][0],
                       None if i%7==0 else vendors[(i*11)%31][0],
                       ("Motor","Property","Travel")[i%3],
                       amounts[i%len(amounts)], ("Open","Closed")[i%2]))
    return agents, vendors, claims

def connect():
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA)
    if db.execute("PRAGMA foreign_keys").fetchone() != (1,):
        db.close()
        raise RuntimeError("Foreign key enforcement unavailable")
    return db

def oracle(agents, vendors, claims):
    """Independent aggregation directly over generated tuples, no SQL."""
    lookup = dict(agents)
    groups = {name: defaultdict(lambda: [0,0]) for name in
              ("products","regions","agents","vendors","statuses")}
    for agent, region in agents:
        groups["agents"][agent]
        groups["regions"][region]
    for vendor, _ in vendors:
        groups["vendors"][vendor]
    groups["vendors"]["UNASSIGNED"]
    total = high = 0
    for _, agent, vendor, product, amount, status in claims:
        total += amount
        high += int(amount >= 50000)
        for group, key in (("products",product),("regions",lookup[agent]),("agents",agent),
                           ("vendors",vendor or "UNASSIGNED"),("statuses",status)):
            entry = groups[group][key]
            entry[0] += 1
            entry[1] += amount
    result = dict(scope="INDEPENDENT_SYNTHETIC_ONLY", historical_baseline="NOT_RUN",
                  unit="fictional_minor_units",threshold_minor=50000,
                  claims=len(claims),amount_minor=total,high_value=high)
    for group, entries in groups.items():
        result[group] = [[key,*entries[key]] for key in sorted(entries)]
    return result

def joined_claims(db):
    return db.execute("""SELECT c.claim_id,c.agent_id,c.vendor_id,c.product,
        c.amount_minor,c.status,a.region,v.service FROM claims c
        JOIN agents a ON a.agent_id=c.agent_id
        LEFT JOIN vendors v ON v.vendor_id=c.vendor_id ORDER BY c.claim_id""").fetchall()

def verify(db, agents, vendors, claims):
    expected = oracle(agents,vendors,claims)
    actual = base.report(db)
    if actual != expected:
        raise ValueError("SQL report disagrees with independent Python oracle")
    agent_map,vendor_map = dict(agents),dict(vendors)
    expected_join = sorted((*c,agent_map[c[1]],vendor_map.get(c[2])) for c in claims)
    joined = joined_claims(db)
    if joined != expected_join:
        raise ValueError("Claim-grain SQL join differs from input identity/value contract")
    if len({r[0] for r in joined}) != len(claims):
        raise ValueError("Claim grain not unique")
    return actual

def execute(n):
    a,v,c = fixture(n)
    with closing(connect()) as db:
        base.load(db,a,v,c)
        result = verify(db,a,v,c)
    return dict(rows=n,agents=len(a),vendors=len(v),claims=result["claims"],
                amount_minor=result["amount_minor"],high_value=result["high_value"],
                unassigned=next(r[1] for r in result["vendors"] if r[0]=="UNASSIGNED"),
                group_report_sha256=hashlib.sha256(base.canonical(result)).hexdigest())

def canonical():
    return (json.dumps(dict(scope="INDEPENDENT_SYNTHETIC_ONLY",
                            historical_baseline="NOT_RUN",unit="fictional_minor_units",
                            scales=[execute(n) for n in SIZES]),
                       sort_keys=True,indent=2,allow_nan=False)+"\n").encode()

class ScaleTests(unittest.TestCase):
    def setUp(self):
        self.a,self.v,self.c=fixture(128)
        self.db=connect()
        self.addCleanup(self.db.close)
        base.load(self.db,self.a,self.v,self.c)

    def test_scale_cases(self):
        for n in SIZES:
            with self.subTest(n=n):
                self.assertEqual(execute(n)["claims"],n)
    def test_independent_reconciliation(self):
        self.assertEqual(verify(self.db,self.a,self.v,self.c),oracle(self.a,self.v,self.c))
    def test_deterministic_fixture(self):
        self.assertEqual(fixture(128),fixture(128))
    def test_invalid_scale(self):
        for n in (0,-1,100001,True,1.5):
            with self.subTest(n=n),self.assertRaises(ValueError):
                fixture(n)
    def test_no_lost_optional_vendor(self):
        self.assertEqual(sum(r[2] is None for r in joined_claims(self.db)),19)
        self.assertEqual(len(joined_claims(self.db)),128)
    def test_idle_dimensions(self):
        r=verify(self.db,self.a,self.v,self.c)
        self.assertIn(["SYN-A-64",0,0],r["agents"])
        self.assertIn(["SYN-V-32",0,0],r["vendors"])
    def test_balanced_money_corruption_detected(self):
        with self.db:
            self.db.execute("UPDATE claims SET amount_minor=amount_minor+1 WHERE claim_id='SYN-C-000001'")
            self.db.execute("UPDATE claims SET amount_minor=amount_minor-1 WHERE claim_id='SYN-C-000002'")
        with self.assertRaises(ValueError):
            verify(self.db,self.a,self.v,self.c)
    def test_dimension_drift_detected(self):
        with self.db:
            self.db.execute("UPDATE agents SET region='South' WHERE agent_id='SYN-A-01'")
        with self.assertRaises(ValueError):
            verify(self.db,self.a,self.v,self.c)
    def test_deleted_claim_detected(self):
        with self.db:
            self.db.execute("DELETE FROM claims WHERE claim_id='SYN-C-000001'")
        with self.assertRaises(ValueError):
            verify(self.db,self.a,self.v,self.c)
    def test_repeated_amounts_and_threshold(self):
        r=verify(self.db,self.a,self.v,self.c)
        self.assertEqual(r["high_value"],48)
        self.assertEqual(r["amount_minor"],4064016)
        self.assertEqual(r["claims"],128)
    def test_vendor_service_drift_detected(self):
        with self.db:
            self.db.execute("UPDATE vendors SET service='Assessment' WHERE vendor_id='SYN-V-01'")
        with self.assertRaises(ValueError):
            verify(self.db,self.a,self.v,self.c)

if __name__=="__main__":
    if not unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(ScaleTests)).wasSuccessful():
        raise SystemExit(1)
    first,second=canonical(),canonical()
    if first!=second:
        raise ValueError("Repeated scale reports differ")
    print(first.decode(),end="")
    print("PASS: scale reports byte-identical; SHA256",hashlib.sha256(first).hexdigest())
