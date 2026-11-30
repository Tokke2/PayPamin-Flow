"""New contractual P2 fees must agree in PDF, email, snapshots and exports."""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

import pymupdf
from test_database import load_headless_app


class CumulativeReminderFeeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = load_headless_app(self.root)
        self.app.DB_PATH = self.root / 'fees.sqlite3'
        self.app.JOURNAL_PATH = self.root / 'journal.json'
        self.app.EXPORT_DIR = self.root / 'export'
        self.app.EXPORT_DIR.mkdir(exist_ok=True)
        self.app.init_db()
        self.app.set_language('sv')
        self.app.set_setting('fee_model', 'per_reminder')
        self.app.set_setting('p2_days', '0')
        self.app.set_setting('payment_deadline_days', '0')
        self.addCleanup(self.cleanup)
        for name in ('open_path', 'reveal_file'):
            mocked = patch.object(self.app, name)
            mocked.start()
            self.addCleanup(mocked.stop)

    def cleanup(self):
        self.app.set_language('sv')
        for handler in self.app.logger.handlers[:]:
            self.app.logger.removeHandler(handler)
            handler.close()
        self.temp.cleanup()

    def invoice(self, paid=0):
        values = dict(customer='Kund AB', invoice_no='CUM-1', due_date='2000-01-01',
                      invoice_date='1999-12-01', amount=1000.0, paid=paid,
                      currency='SEK', customer_type='business', fee_agreement='contract',
                      template_vendor='', reviewed=1, source='', source_hash='cum-1', note='Arbete', email='customer@example.test')
        self.assertIsNone(self.app.save_invoice_record(values))
        return self.saved()

    def saved(self):
        with self.app.connect() as db:
            return db.execute('SELECT * FROM invoices').fetchone()

    def owner(self, row):
        owner = SimpleNamespace(selected=lambda: row, refresh=Mock(), open_reminder_email=Mock(),
                                choose_reminder_details=lambda _r, _l: ('', '', '', ''),
                                invoice_logo=lambda _r: ('', ''))
        for method in ('write_letter', 'write_pdf', 'update_reminder_logo'):
            setattr(owner, method, MethodType(getattr(self.app.ReminderApp, method), owner))
        return owner

    @staticmethod
    def pdf_text(path):
        with pymupdf.open(path) as pdf:
            return ' '.join(' '.join(page.get_text() for page in pdf).split())

    def create_both(self, paid=0):
        owner = self.owner(self.invoice(paid))
        with patch.object(self.app.messagebox, 'askyesno', create=True, return_value=True) as confirm:
            result = self.app.ReminderApp.make_reminder(owner)
        self.assertIsNotNone(result)
        return owner, self.saved(), result, confirm

    def test_new_p2_totals_agree_in_pdf_email_confirmation_and_journal(self):
        for language in ('sv', 'en'):
            with self.subTest(language=language):
                self.app.set_language(language)
                # One invoice per language run, no carry-over from the first.
                with self.app.connect() as db:
                    db.execute('DELETE FROM reminder_events')
                    db.execute('DELETE FROM invoices')
                owner, row, output, confirm = self.create_both()
                p1 = self.app.read_reminder_snapshot(row['p1_snapshot'])['terms']
                p2 = self.app.read_reminder_snapshot(row['p2_snapshot'])['terms']
                self.assertEqual((p1['fee_current'], p1['fee_total']), (150.0, 150.0))
                self.assertEqual((p2['fee_previous'], p2['fee_current'], p2['fee_total']), (150.0, 150.0, 300.0))
                self.assertEqual(p2['fee'], 150.0)  # Validate the unit fee, not 300.
                self.assertEqual(p2['interest_rate'], 23.0)
                self.assertEqual(self.app.charged_fee_for(row), 300.0)
                self.assertEqual(row['sent_count'], 2)
                exported = self.app.ReminderApp.export_records(owner, [(row, 'P2', 1000.0)])
                self.assertEqual(exported[0]['fee'], 300.0)
                text = self.pdf_text(output)
                self.assertIn(self.app.money(1300.0, 'SEK'), text)
                email = self.app.build_reminder_email_content(row, 'P2', ['customer@example.test'])['body']
                for amount in (150.0, 300.0, 1300.0):
                    self.assertIn(self.app.money(amount, 'SEK'), email)
                self.assertIn('Avgift P2' if language == 'sv' else 'P2 fee', text)
                self.assertIn(self.app.money(300.0, 'SEK'), confirm.call_args.args[1])
                journal = json.loads(self.app.JOURNAL_PATH.read_text())
                event = next(item for item in journal['reminders'] if item['level'] == 'P2')
                self.assertEqual(event['terms']['fee_total'], 300.0)
                self.assertEqual(event['terms']['fee_current'], 150.0)

    def test_partial_payment_changes_principal_not_the_two_new_fees(self):
        _owner, row, output, _confirm = self.create_both(paid=250.0)
        self.assertIn(self.app.money(1050.0, 'SEK'), self.pdf_text(output))
        email = self.app.build_reminder_email_content(row, 'P2', ['customer@example.test'])['body']
        self.assertIn(self.app.money(1050.0, 'SEK'), email)

    def test_reprinting_p2_never_adds_a_third_fee(self):
        owner, row, output, _confirm = self.create_both()
        snapshot = row['p2_snapshot']
        self.app.set_setting('fee_model', 'statutory')
        for _ in range(2):
            self.assertEqual(self.app.ReminderApp.update_p2_logo(owner, self.saved(), ''), output)
        saved = self.saved()
        self.assertEqual(saved['p2_snapshot'], snapshot)
        self.assertEqual(saved['sent_count'], 2)
        self.assertEqual(self.app.charged_fee_for(saved), 300.0)
        self.assertIn(self.app.money(1300.0, 'SEK'), self.pdf_text(output))

    def test_legacy_p2_without_components_stays_at_the_original_total(self):
        row = self.invoice()
        p1 = self.app.capture_reminder_snapshot(row, 150.0, '2026-01-01', 'P1')
        values = dict(row, p1_date='2026-01-01', p1_snapshot=p1)
        p2 = json.loads(self.app.capture_reminder_snapshot(values, 150.0, '2026-01-10', 'P2'))
        for key in ('fee_previous', 'fee_current', 'fee_total'):
            p2['terms'].pop(key)
        with self.app.connect() as db:
            db.execute('UPDATE invoices SET p1_date=?,p1_snapshot=?,p2_date=?,p2_snapshot=?,sent_count=2',
                       ('2026-01-01', p1, '2026-01-10', json.dumps(p2)))
        row = self.saved()
        owner = self.owner(row)
        result = self.app.ReminderApp.update_p2_logo(owner, row, '')
        self.assertIn(self.app.money(1150.0, 'SEK'), self.pdf_text(result))
        self.assertEqual(self.app.charged_fee_for(self.saved()), 150.0)
        email = self.app.build_reminder_email_content(self.saved(), 'P2', ['customer@example.test'])['body']
        self.assertIn(self.app.money(1150.0, 'SEK'), email)
        self.assertNotIn(self.app.money(1300.0, 'SEK'), email)

    def test_new_p2_keeps_p1_model_after_a_settings_change(self):
        row = self.invoice()
        snapshot = self.app.capture_reminder_snapshot(row, 150.0, '2026-01-01', 'P1')
        values = dict(row, p1_date='2026-01-01', p1_snapshot=snapshot)
        self.app.set_setting('fee_model', 'statutory')
        terms = json.loads(self.app.capture_reminder_snapshot(values, 150.0, '2026-01-10', 'P2'))['terms']
        self.assertEqual(terms['fee_model'], 'per_reminder')
        self.assertEqual(terms['fee_total'], 300.0)

    def test_statutory_p2_never_adds_a_second_charge(self):
        self.app.set_setting('fee_model', 'statutory')
        _owner, row, output, _confirm = self.create_both()
        terms = self.app.read_reminder_snapshot(row['p2_snapshot'])['terms']
        self.assertEqual((terms['fee_previous'], terms['fee_current'], terms['fee_total']), (450.0, 0.0, 450.0))
        self.assertEqual(self.app.charged_fee_for(row), 450.0)
        self.assertIn(self.app.money(1450.0, 'SEK'), self.pdf_text(output))

    def test_failed_p2_pdf_does_not_record_another_charge(self):
        row = self.invoice()
        owner = self.owner(row)
        real_write = owner.write_letter
        def write(record, level, fee, logo):
            return real_write(record, level, fee, logo) if level == 'P1' else None
        owner.write_letter = write
        with patch.object(self.app.messagebox, 'askyesno', create=True, return_value=True):
            self.app.ReminderApp.make_reminder(owner)
        saved = self.saved()
        self.assertEqual(saved['sent_count'], 1)
        self.assertFalse(saved['p2_date'])
        self.assertFalse(saved['p2_snapshot'])
        self.assertEqual(self.app.charged_fee_for(saved), 150.0)

    def test_new_rate_is_always_23_and_snapshot_arithmetic_is_validated(self):
        row = self.invoice()
        self.app.set_setting('interest', '99')
        for model in ('per_reminder', 'statutory'):
            self.app.set_setting('fee_model', model)
            self.assertEqual(self.app.current_reminder_terms(150.0)['interest_rate'], 23.0)
        with self.assertRaises(ValueError):
            self.app.reminder_fee_breakdown(row, 'P2', 150.0,
                {'fee_previous': 150.0, 'fee_current': 150.0, 'fee_total': 150.0})

    def test_statutory_legacy_above_cap_is_preserved_in_real_pdf(self):
        self.app.set_setting('fee_model', 'statutory')
        row = self.invoice()
        snapshot = self.app.capture_reminder_snapshot(row, 500.0, '2026-01-01', 'P1')
        with self.app.connect() as db:
            db.execute('UPDATE invoices SET p1_date=?,p1_snapshot=?,sent_count=1', ('2026-01-01', snapshot))
        self.app.reminder_file_path(self.saved(), 'P1', date(2026, 1, 1)).touch()
        owner = self.owner(self.saved())
        with patch.object(self.app.messagebox, 'askyesno', create=True, return_value=True):
            output = self.app.ReminderApp.make_reminder(owner)
        self.assertIn(self.app.money(1500.0, 'SEK'), self.pdf_text(output))
        terms = self.app.read_reminder_snapshot(self.saved()['p2_snapshot'])['terms']
        self.assertEqual((terms['fee_current'], terms['fee_total']), (0.0, 500.0))

    def test_invalid_fee_components_are_rejected(self):
        row = self.invoice()
        for invalid in (-1, float('nan'), float('inf'), 'bad'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.app.reminder_fee_breakdown(row, 'P1', 150.0,
                    {'fee_previous': 0, 'fee_current': invalid, 'fee_total': 150.0})

    def test_failed_p1_pdf_records_no_fee_or_history(self):
        row = self.invoice()
        owner = self.owner(row)
        owner.write_letter = Mock(return_value=None)
        with patch.object(self.app.messagebox, 'askyesno', create=True, return_value=True):
            self.assertIsNone(self.app.ReminderApp.make_reminder(owner))
        saved = self.saved()
        self.assertEqual(saved['sent_count'], 0)
        self.assertFalse(saved['p1_date'])
        self.assertFalse(saved['p1_snapshot'])
        self.assertEqual(self.app.charged_fee_for(saved), 0.0)
