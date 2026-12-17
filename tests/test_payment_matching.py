"""Synthetic bank rows only; allocation is explicit, atomic and company-local."""
import copy
from pathlib import Path
import tempfile
import unittest

from payment_matching import PaymentMatcher, PaymentMatchError, invoice_state, payment_values
from test_payment_templates import factory

DIGEST='a'*64


def bank_row(reference='6585',amount='1250,00',day='2026-11-25',**values):
    return {'page':0,'record':0,'status':'fortnox','values':dict(reference=reference,amount=amount,date=day,**values)}


def match_factory(path):
    connect=factory(path)
    with connect() as db:
        db.execute('''CREATE TABLE invoices (
            id INTEGER PRIMARY KEY,invoice_no TEXT,customer TEXT,amount REAL,paid REAL,
            currency TEXT,ignored INTEGER DEFAULT 0,reviewed INTEGER DEFAULT 1,
            paid_before_marking REAL,paid_marked_at TEXT DEFAULT '',paid_marked_source TEXT DEFAULT '',
            p1_snapshot TEXT DEFAULT 'historic p1',p2_snapshot TEXT DEFAULT 'historic p2',
            sent_count INTEGER DEFAULT 2,source TEXT DEFAULT '',note TEXT DEFAULT 'existing note')''')
    return connect


def add_invoice(connect,number='6585',amount=1250,paid=0,currency='SEK',**extra):
    with connect() as db:
        identity=db.execute('INSERT INTO invoices(invoice_no,customer,amount,paid,currency) VALUES(?,?,?,?,?)',
                            (number,'Example Customer',amount,paid,currency)).lastrowid
        for field,value in extra.items():
            if field not in ('ignored','reviewed'):raise ValueError(field)
            db.execute(f'UPDATE invoices SET {field}=? WHERE id=?',(value,identity))
    return identity


class PaymentMatchingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.connect=match_factory(Path(self.temp.name)/'company.sqlite')
        self.matcher=PaymentMatcher(self.connect)
        self.identity=add_invoice(self.connect)
        self.row=bank_row()

    def invoice(self,identity=None):
        import sqlite3
        with self.connect() as db:
            db.row_factory=sqlite3.Row
            return dict(db.execute('SELECT * FROM invoices WHERE id=?',(identity or self.identity,)).fetchone())

    def apply(self,row=None,identity=None,**kwargs):
        return self.matcher.apply(row or self.row,DIGEST,invoice_state(self.invoice(identity)),**kwargs)

    def test_paid_invoice_requires_explicit_evidence_link_without_any_invoice_update(self):
        with self.connect() as db:db.execute('UPDATE invoices SET paid=amount')
        before=self.invoice()
        with self.assertRaises(PaymentMatchError):self.apply()
        result=self.apply(link_already_paid=True)
        self.assertTrue(result['already_paid'])
        self.assertTrue(result['fully_paid'])
        self.assertEqual(self.invoice(),before)
        with self.connect() as db:
            link=db.execute('SELECT previous_paid,new_paid FROM bank_payment_allocations').fetchone()
        self.assertEqual(link,(1250,1250))
        with self.assertRaises(PaymentMatchError):self.apply(link_already_paid=True)
        self.assertEqual(self.invoice(),before)

    def test_evidence_link_retains_currency_review_stale_and_overpayment_guards(self):
        with self.connect() as db:db.execute('UPDATE invoices SET paid=amount')
        for row in (bank_row(currency='EUR'),bank_row(amount='1251,00')):
            with self.assertRaises(PaymentMatchError):self.apply(row,link_already_paid=True)
        expected=invoice_state(self.invoice())
        with self.connect() as db:db.execute('UPDATE invoices SET reviewed=0')
        with self.assertRaises(PaymentMatchError):self.matcher.apply(self.row,DIGEST,expected,link_already_paid=True)
        with self.assertRaises(PaymentMatchError):self.apply(link_already_paid=True)
        self.assertIsNone(self.matcher.existing(self.row,DIGEST))

    def test_exact_candidate_is_only_proposed_and_confirmation_sets_paid(self):
        before=self.invoice()
        self.assertEqual(self.matcher.candidates(self.row)[0]['id'],self.identity)
        self.assertEqual(self.invoice(),before)
        result=self.apply()
        after=self.invoice()
        self.assertEqual(after['paid'],1250)
        self.assertEqual(after['paid_before_marking'],0)
        self.assertEqual(after['paid_marked_source'],'bank')
        self.assertTrue(result['fully_paid']);self.assertEqual(result['remaining'],0)
        for field in ('p1_snapshot','p2_snapshot','sent_count','source','note'):
            self.assertEqual(after[field],before[field])
        with self.connect() as db:
            record=db.execute('SELECT payment_date,amount_cents FROM bank_payment_allocations').fetchone()
        self.assertEqual(record,('2026-11-25',125000))

    def test_partial_payment_leaves_rest_open_and_second_payment_can_complete(self):
        result=self.apply(bank_row(amount='250,00'))
        self.assertFalse(result['fully_paid']);self.assertEqual(result['remaining'],1000)
        self.assertEqual(self.invoice()['paid'],250)
        result=self.matcher.apply(bank_row(amount='1000,00',day='2026-11-26'),'b'*64,invoice_state(self.invoice()))
        self.assertTrue(result['fully_paid'])
        self.assertEqual(self.invoice()['paid_before_marking'],250)

    def test_existing_partial_amount_is_not_replaced(self):
        with self.connect() as db:db.execute('UPDATE invoices SET paid=250 WHERE id=?',(self.identity,))
        result=self.apply(bank_row(amount='1000,00'))
        self.assertTrue(result['fully_paid']);self.assertEqual(self.invoice()['paid_before_marking'],250)

    def test_overpayment_currency_ignored_and_unreviewed_invoices_are_blocked(self):
        for changes in ({'paid':100},{'currency':'EUR'},{'ignored':1},{'reviewed':0}):
            with self.subTest(changes=changes):
                with self.connect() as db:
                    db.execute("UPDATE invoices SET paid=0,currency='SEK',ignored=0,reviewed=1")
                    for field,value in changes.items():db.execute(f'UPDATE invoices SET {field}=?',(value,))
                before=self.invoice()
                with self.assertRaises(PaymentMatchError):self.apply()
                self.assertEqual(self.invoice(),before)
        with self.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM bank_payment_allocations').fetchone()[0],0)

    def test_duplicate_pdf_copy_resave_and_retarget_are_blocked_persistently(self):
        self.apply(bank_row(amount='100,00'))
        other=add_invoice(self.connect,number='7000')
        reopened=PaymentMatcher(self.connect)
        self.assertIsNotNone(reopened.existing(bank_row(amount='100,00'),'b'*64))
        with self.assertRaises(PaymentMatchError):
            reopened.apply(bank_row(amount='100,00'),'b'*64,invoice_state(self.invoice(other)),allow_different_reference=True)
        # Same PDF record cannot be retargeted even with a corrected reading.
        with self.assertRaises(PaymentMatchError):
            self.apply(bank_row(reference='7000',amount='50,00'),identity=other)
        self.assertEqual(self.invoice(other)['paid'],0)

    def test_identical_values_need_distinct_mapped_bank_ids_for_multiple_real_payments(self):
        self.apply(bank_row(amount='100,00',transaction_id='EXAMPLE-TX-1'))
        second=bank_row(amount='100,00',transaction_id='EXAMPLE-TX-2')
        self.matcher.apply(second,'b'*64,invoice_state(self.invoice()))
        self.assertEqual(self.invoice()['paid'],200)
        with self.assertRaises(PaymentMatchError):
            self.matcher.apply(second,'c'*64,invoice_state(self.invoice()))

    def test_same_bank_id_with_changed_amount_reference_or_date_still_cannot_rebook(self):
        self.apply(bank_row(amount='100,00',transaction_id='EXAMPLE-TX'))
        changed=bank_row(reference='7000',amount='200,00',day='2026-11-26',transaction_id='EXAMPLE-TX')
        self.assertIsNotNone(self.matcher.existing(changed,'b'*64))

    def test_stale_invoice_selection_and_deleted_invoice_never_write(self):
        expected=invoice_state(self.invoice())
        with self.connect() as db:db.execute('UPDATE invoices SET paid=50')
        with self.assertRaises(PaymentMatchError):self.matcher.apply(self.row,DIGEST,expected)
        with self.connect() as db:db.execute('DELETE FROM invoices')
        with self.assertRaises(PaymentMatchError):self.matcher.apply(self.row,DIGEST,expected)

    def test_manual_different_invoice_requires_specific_override(self):
        other=add_invoice(self.connect,number='7000')
        with self.assertRaises(PaymentMatchError):self.apply(identity=other)
        self.apply(identity=other,allow_different_reference=True)
        self.assertEqual(self.invoice()['paid'],0)
        self.assertEqual(self.invoice(other)['paid'],1250)

    def test_same_number_multiple_candidates_are_not_chosen_by_amount_or_customer(self):
        add_invoice(self.connect,amount=500)
        self.assertEqual(len(self.matcher.candidates(self.row)),2)
        other=add_invoice(self.connect,number='7000')
        self.assertNotIn(other,[r['id'] for r in self.matcher.candidates(self.row)])
        self.assertEqual(self.matcher.candidates(self.row,'7000')[0]['id'],other)
        self.assertEqual(self.matcher.candidates(self.row,'%'),[])

    def test_invalid_foreign_missing_date_and_negative_amount_never_allocate(self):
        for row in (bank_row(reference='C26-1'),bank_row(reference='IF25-2'),bank_row(amount='-1,00'),
                    bank_row(day='2026-02-30'),bank_row(reference='6585 584'),bank_row(amount='0,00')):
            with self.subTest(row=row),self.assertRaises(PaymentMatchError):self.apply(row)
        self.assertEqual(self.invoice()['paid'],0)

    def test_explicit_currency_and_amount_currency_must_agree(self):
        self.assertEqual(payment_values(bank_row(amount='1250,00 EUR'))['currency'],'EUR')
        with self.assertRaises(PaymentMatchError):payment_values(bank_row(amount='1250,00 EUR',currency='SEK'))

    def test_failed_history_insert_rolls_back_invoice_payment(self):
        with self.connect() as db:
            db.execute("CREATE TRIGGER fail_allocation BEFORE INSERT ON bank_payment_allocations BEGIN SELECT RAISE(ABORT,'test failure'); END")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):self.apply()
        self.assertEqual(self.invoice()['paid'],0)
        self.assertIsNone(self.matcher.existing(self.row,DIGEST))

    def test_company_isolation_no_cross_company_lookup_or_payment(self):
        other_connect=match_factory(Path(self.temp.name)/'other.sqlite')
        other=PaymentMatcher(other_connect)
        self.assertEqual(other.candidates(self.row),[])
        with self.assertRaises(PaymentMatchError):other.apply(self.row,DIGEST,invoice_state(self.invoice()))
        add_invoice(other_connect)
        self.apply()
        self.assertIsNone(other.existing(self.row,DIGEST))
        self.assertEqual(other.candidates(self.row)[0]['paid'],0)

    def test_already_paid_invoice_never_increases_beyond_total(self):
        with self.connect() as db:db.execute('UPDATE invoices SET paid=amount')
        with self.assertRaises(PaymentMatchError):self.apply()
        self.assertEqual(self.invoice()['paid'],1250)
