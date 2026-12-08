"""Independent SQLite illustration of reconciliation grain; fabricated data only."""
import sqlite3
import unittest

FIXTURE = '''
CREATE TABLE orders (id INTEGER PRIMARY KEY);
CREATE TABLE items (id INTEGER PRIMARY KEY, order_id INTEGER, amount INTEGER);
CREATE TABLE payments (id INTEGER PRIMARY KEY, order_id INTEGER, amount INTEGER);
INSERT INTO orders VALUES (1), (2), (3), (4);
INSERT INTO items VALUES (1,1,60), (2,1,90), (3,2,80), (4,4,0);
INSERT INTO payments VALUES (1,1,50), (2,1,50), (3,1,50), (4,3,20), (5,4,0);
'''

RAW_JOIN = '''
SELECT COUNT(*), SUM(i.amount), SUM(p.amount)
FROM items i JOIN payments p ON p.order_id = i.order_id
WHERE i.order_id = 1
'''

RECONCILE = '''
WITH item_totals AS (
    SELECT order_id, CASE WHEN COUNT(amount) = COUNT(*) THEN SUM(amount) END AS item_total
    FROM items GROUP BY order_id
), payment_totals AS (
    SELECT order_id, CASE WHEN COUNT(amount) = COUNT(*) THEN SUM(amount) END AS payment_total
    FROM payments GROUP BY order_id
)
SELECT o.id, i.item_total, p.payment_total,
       CASE WHEN i.item_total IS NULL OR p.payment_total IS NULL THEN 'NOT_COMPARABLE'
            WHEN i.item_total = p.payment_total THEN 'MATCH'
            ELSE 'MISMATCH' END AS status
FROM orders o
LEFT JOIN item_totals i ON i.order_id = o.id
LEFT JOIN payment_totals p ON p.order_id = o.id
ORDER BY o.id
'''

class GrainTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript(FIXTURE)

    def test_raw_join_multiplies_both_sides(self):
        self.assertEqual(self.db.execute(RAW_JOIN).fetchone(), (6,450,300))

    def test_reconciliation_one_row_per_order(self):
        rows = self.db.execute(RECONCILE).fetchall()
        self.assertEqual(rows, [(1,150,150,'MATCH'), (2,80,None,'NOT_COMPARABLE'),
                                (3,None,20,'NOT_COMPARABLE'), (4,0,0,'MATCH')])
        self.assertEqual(len({r[0] for r in rows}), 4)

    def test_missing_is_not_zero(self):
        rows = self.db.execute(RECONCILE).fetchall()
        self.assertIsNone(rows[1][2])
        self.assertIsNone(rows[2][1])
        self.assertEqual(rows[3][1:3], (0,0))

    def test_unequal_totals_are_not_silently_corrected(self):
        self.db.execute('UPDATE payments SET amount=49 WHERE id=1')
        self.assertEqual(self.db.execute(RECONCILE).fetchone(), (1,150,149,'MISMATCH'))

    def test_distinct_amounts_undercount_repeated_valid_payments(self):
        distinct_sum = self.db.execute('SELECT SUM(DISTINCT amount) FROM payments WHERE order_id=1').fetchone()[0]
        self.assertEqual(distinct_sum, 50)
        self.assertEqual(self.db.execute(RECONCILE).fetchone(), (1,150,150,'MATCH'))

    def test_order_with_neither_side_is_preserved(self):
        self.db.execute('INSERT INTO orders VALUES (5)')
        self.assertEqual(self.db.execute(RECONCILE).fetchall()[-1], (5,None,None,'NOT_COMPARABLE'))

    def test_partial_null_amount_does_not_create_false_match(self):
        self.db.execute('UPDATE payments SET amount=NULL WHERE id=1')
        self.assertEqual(self.db.execute(RECONCILE).fetchone(), (1,150,None,'NOT_COMPARABLE'))

    def test_all_null_amounts_are_not_zero(self):
        self.db.execute('UPDATE items SET amount=NULL WHERE order_id=4')
        self.assertEqual(self.db.execute(RECONCILE).fetchall()[-1], (4,None,0,'NOT_COMPARABLE'))

if __name__ == '__main__':
    unittest.main(verbosity=2)
