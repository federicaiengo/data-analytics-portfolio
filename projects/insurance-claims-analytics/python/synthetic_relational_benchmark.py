#!/usr/bin/env python3
"""Independent fictional relational insurance benchmark (SQLite, stdlib).

No historical files, personal records, currency assumptions or historical KPI
targets are used. Values are invented integer minor units, not real losses.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import unittest
from contextlib import closing

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE agents (
  agent_id TEXT PRIMARY KEY NOT NULL CHECK(agent_id GLOB 'SYN-A-[0-9][0-9]'),
  region TEXT NOT NULL CHECK(region IN ('North','South','West'))
) STRICT;
CREATE TABLE vendors (
  vendor_id TEXT PRIMARY KEY NOT NULL CHECK(vendor_id GLOB 'SYN-V-[0-9][0-9]'),
  service TEXT NOT NULL CHECK(service IN ('Repair','Assessment'))
) STRICT;
CREATE TABLE claims (
  claim_id TEXT PRIMARY KEY NOT NULL CHECK(claim_id GLOB 'SYN-C-[0-9][0-9][0-9]'),
  agent_id TEXT NOT NULL REFERENCES agents(agent_id),
  vendor_id TEXT REFERENCES vendors(vendor_id),
  product TEXT NOT NULL CHECK(product IN ('Property','Motor','Travel')),
  amount_minor INTEGER NOT NULL CHECK(amount_minor BETWEEN 0 AND 1000000000),
  status TEXT NOT NULL CHECK(status IN ('Open','Closed'))
) STRICT;
"""
AGENTS = (("SYN-A-01","North"),("SYN-A-02","South"),("SYN-A-03","West"),("SYN-A-04","West"))
VENDORS = (("SYN-V-01","Repair"),("SYN-V-02","Assessment"),("SYN-V-03","Repair"))
CLAIMS = (
    ("SYN-C-001","SYN-A-01","SYN-V-01","Motor",12000,"Closed"),
    ("SYN-C-002","SYN-A-01","SYN-V-02","Property",50000,"Open"),
    ("SYN-C-003","SYN-A-02","SYN-V-01","Motor",49999,"Closed"),
    ("SYN-C-004","SYN-A-02",None,"Travel",0,"Open"),
    ("SYN-C-005","SYN-A-03","SYN-V-02","Property",80000,"Open"),
    ("SYN-C-006","SYN-A-03",None,"Travel",1000,"Closed"),
    ("SYN-C-007","SYN-A-01","SYN-V-01","Motor",12000,"Open"),
    ("SYN-C-008","SYN-A-02","SYN-V-02","Property",50001,"Closed"),
)
THRESHOLD = 50000
# Independently specified hand-calculated expectations for the fictional fixture.
EXPECTED = {
    "scope": "INDEPENDENT_SYNTHETIC_ONLY",
    "historical_baseline": "NOT_RUN",
    "unit": "fictional_minor_units",
    "threshold_minor": 50000,
    "claims": 8, "amount_minor": 255000, "high_value": 3,
    "products": [["Motor",3,73999],["Property",3,180001],["Travel",2,1000]],
    "regions": [["North",3,74000],["South",3,100000],["West",2,81000]],
    "agents": [["SYN-A-01",3,74000],["SYN-A-02",3,100000],["SYN-A-03",2,81000],["SYN-A-04",0,0]],
    "vendors": [["SYN-V-01",3,73999],["SYN-V-02",3,180001],["SYN-V-03",0,0],["UNASSIGNED",2,1000]],
    "statuses": [["Closed",4,113000],["Open",4,142000]],
}
def connect():
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA)
    if db.execute("PRAGMA foreign_keys").fetchone() != (1,):
        db.close()
        raise RuntimeError("Foreign key enforcement unavailable")
    return db

def load(db, agents=AGENTS, vendors=VENDORS, claims=CLAIMS):
    # All three tables are loaded atomically; an invalid foreign key must not
    # leave a partially loaded dataset.
    with db:
        db.executemany("INSERT INTO agents VALUES (?,?)", agents)
        db.executemany("INSERT INTO vendors VALUES (?,?)", vendors)
        db.executemany("INSERT INTO claims VALUES (?,?,?,?,?,?)", claims)
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Referential integrity failure")

def rows(db, sql):
    return [list(row) for row in db.execute(sql)]

def report(db):
    if db.execute("PRAGMA foreign_keys").fetchone() != (1,) or db.execute("PRAGMA foreign_key_check").fetchall():
        raise ValueError("Foreign key contract failed")
    n, total, high = db.execute(
        "SELECT COUNT(*),COALESCE(SUM(amount_minor),0),COALESCE(SUM(amount_minor>=?),0) FROM claims",
        (THRESHOLD,),
    ).fetchone()
    if not n:
        raise ValueError("Empty fixture")
    result = {
        "scope": "INDEPENDENT_SYNTHETIC_ONLY",
        "historical_baseline": "NOT_RUN",
        "unit": "fictional_minor_units",
        "threshold_minor": THRESHOLD,
        "claims": n, "amount_minor": total, "high_value": high,
        "products": rows(db, "SELECT product,COUNT(*),SUM(amount_minor) FROM claims GROUP BY product ORDER BY product"),
        "regions": rows(db, """SELECT a.region,COUNT(c.claim_id),COALESCE(SUM(c.amount_minor),0)
            FROM agents a LEFT JOIN claims c ON c.agent_id=a.agent_id GROUP BY a.region ORDER BY a.region"""),
        "agents": rows(db, """SELECT a.agent_id,COUNT(c.claim_id),COALESCE(SUM(c.amount_minor),0)
            FROM agents a LEFT JOIN claims c ON c.agent_id=a.agent_id GROUP BY a.agent_id ORDER BY a.agent_id"""),
        "vendors": rows(db, """SELECT v.vendor_id,COUNT(c.claim_id),COALESCE(SUM(c.amount_minor),0)
            FROM vendors v LEFT JOIN claims c ON c.vendor_id=v.vendor_id GROUP BY v.vendor_id
            UNION ALL SELECT 'UNASSIGNED',COUNT(*),COALESCE(SUM(amount_minor),0)
            FROM claims WHERE vendor_id IS NULL ORDER BY 1"""),
        "statuses": rows(db, "SELECT status,COUNT(*),SUM(amount_minor) FROM claims GROUP BY status ORDER BY status"),
    }
    for key in ("products","regions","agents","vendors","statuses"):
        if (sum(r[1] for r in result[key]),sum(r[2] for r in result[key])) != (n,total):
            raise ValueError("Count/value reconciliation failed: " + key)
    return result

def canonical(result):
    return json.dumps(result, sort_keys=True, indent=2, allow_nan=False).encode("utf-8") + b"\n"

def run():
    with closing(connect()) as db:
        load(db)
        result = report(db)
    if result != EXPECTED:
        raise AssertionError("Synthetic report differs from independently specified expected results")
    return canonical(result)

class RelationalBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.db = connect()
        self.addCleanup(self.db.close)
        load(self.db)

    def test_exact_fictional_totals(self):
        self.assertEqual(report(self.db), EXPECTED)
    def test_repeat_is_byte_identical(self):
        self.assertEqual(run(), run())
    def test_duplicate_claim_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("INSERT INTO claims VALUES (?,?,?,?,?,?)", CLAIMS[0])
    def test_unknown_agent_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("UPDATE claims SET agent_id='SYN-A-99' WHERE claim_id='SYN-C-001'")
    def test_unknown_vendor_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("UPDATE claims SET vendor_id='SYN-V-99' WHERE claim_id='SYN-C-001'")
    def test_null_agent_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("UPDATE claims SET agent_id=NULL WHERE claim_id='SYN-C-001'")
    def test_optional_vendor_preserved(self):
        self.assertEqual(report(self.db)["vendors"][-1],["UNASSIGNED",2,1000])
    def test_zero_claim_valid(self):
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM claims WHERE amount_minor=0").fetchone(),(1,))
    def test_invalid_money_rejected(self):
        for value in (-1, 1.5, None, "NaN", 1000000001):
            with self.subTest(value=value), self.assertRaises(sqlite3.IntegrityError), self.db:
                self.db.execute("UPDATE claims SET amount_minor=? WHERE claim_id='SYN-C-001'",(value,))
    def test_threshold_boundary(self):
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM claims WHERE amount_minor>=?",(THRESHOLD,)).fetchone(),(3,))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM claims WHERE amount_minor=?", (THRESHOLD,)).fetchone(),(1,))
    def test_idle_dimensions_preserved(self):
        result=report(self.db)
        self.assertIn(["SYN-A-04",0,0],result["agents"])
        self.assertIn(["SYN-V-03",0,0],result["vendors"])
    def test_equal_amount_distinct_claims(self):
        self.assertEqual(self.db.execute("SELECT COUNT(*),SUM(amount_minor) FROM claims WHERE amount_minor=12000").fetchone(),(2,24000))
    def test_invalid_load_rolls_back_all_tables(self):
        with closing(connect()) as db:
            bad = (*CLAIMS,("SYN-C-999","SYN-A-99",None,"Motor",1,"Open"))
            with self.assertRaises(sqlite3.IntegrityError):
                load(db,claims=bad)
            for table in ("agents","vendors","claims"):
                self.assertEqual(db.execute("SELECT COUNT(*) FROM "+table).fetchone(),(0,))
    def test_invalid_categories_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("UPDATE claims SET product='Unknown' WHERE claim_id='SYN-C-001'")
    def test_disabled_integrity_rejected(self):
        self.db.execute("PRAGMA foreign_keys=OFF")
        with self.assertRaises(ValueError):
            report(self.db)
    def test_no_historical_or_personal_input(self):
        result=run().decode("utf-8")
        self.assertIn('"historical_baseline": "NOT_RUN"',result)
        for word in ("CUSTOMER_NAME","SSN","ACCT_NUMBER","ROUTING_NUMBER"):
            self.assertNotIn(word,result)

if __name__ == "__main__":
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(RelationalBenchmarkTests)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise SystemExit(1)
    data=run()
    print(data.decode("utf-8"),end="")
    print("PASS: synthetic relational benchmark; canonical report SHA256",hashlib.sha256(data).hexdigest())
