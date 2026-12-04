"""Published defaults are generic; user-controlled local data survives startup."""
import json
import tempfile
import unittest
from pathlib import Path

from test_database import load_headless_app


class LocalDataPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = load_headless_app(self.root)
        self.app.DB_PATH = self.root / 'private.sqlite3'
        self.app.init_db()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for handler in self.app.logger.handlers[:]:
            self.app.logger.removeHandler(handler)
            handler.close()
        self.temp.cleanup()

    def test_restart_preserves_every_existing_setting_and_financial_snapshot(self):
        values = {'sender_name':'Lokalt Företag', 'payment_details':'Lokalt konto, 123',
                  'reminder_bcc':'copy@example.test', 'fee_model':'per_reminder',
                  'interest':'99', 'fee':'321', 'compensation':'888', 'fee_locked':'1',
                  'logo_file':'private.svg', 'logo_path':'private/location.svg',
                  'private_extension':'local-only'}
        for key, value in values.items():
            self.app.set_setting(key,value)
        frozen = json.dumps({'terms':{'fee':150},'row':{'customer':'Privat kund'}})
        with self.app.connect() as db:
            db.execute("INSERT INTO invoices(customer,invoice_no,due_date,amount,paid,created,p1_snapshot) VALUES(?,?,?,?,?,?,?)",
                       ('Privat kund','PRIVATE-1','2026-11-01',1234,345,'2026-11-01',frozen))
            before_settings = dict(db.execute('SELECT key,value FROM settings').fetchall())
            before_invoice = tuple(db.execute('SELECT * FROM invoices').fetchone())
        for _ in range(2):
            self.app.init_db()
        with self.app.connect() as db:
            self.assertEqual(dict(db.execute('SELECT key,value FROM settings').fetchall()),before_settings)
            self.assertEqual(tuple(db.execute('SELECT * FROM invoices').fetchone()),before_invoice)
        self.assertEqual(self.app.current_reminder_terms(150)['interest_rate'],23)
        self.assertEqual(self.app.current_fee_model(),'per_reminder')

    def test_empty_install_has_no_sender_payment_or_private_copy_defaults(self):
        for key in ('sender_name','payment_details','reminder_bcc'):
            self.assertEqual(self.app.setting(key),'')
        self.assertEqual(self.app.reminder_bcc(),'')

    def test_new_snapshot_freezes_local_sender_and_payment_details(self):
        self.app.set_setting('sender_name','Local Sender')
        self.app.set_setting('payment_details','Local account, 123')
        terms = self.app.current_reminder_terms(150)
        self.app.set_setting('sender_name','Changed Sender')
        self.assertEqual(terms['sender_name'],'Local Sender')
        self.assertEqual(terms['payment_details'],'Local account, 123')

    def test_short_public_docs_keep_donations(self):
        root = Path(__file__).resolve().parents[1]
        text = (root/'README.md').read_text(encoding="utf-8")
        self.assertLess(len(text.splitlines()),30)
        self.assertIn('paypal.me/',text)
        self.assertIn('ko-fi.com/',text)
        self.assertIn('Swish',text)
        self.assertIn('def show_donations(', (root/'paypamin_flow.py').read_text(encoding="utf-8"))
