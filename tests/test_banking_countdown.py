"""Wait periods count bank days throughout, not just at the final date."""
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import patch

import pymupdf
from bankdays import banking_deadline_date, is_swedish_banking_day
from test_database import load_headless_app


class BankingCountdownCalendarTests(unittest.TestCase):
    def test_weekend_in_the_middle_is_not_counted(self):
        self.assertEqual(banking_deadline_date(date(2026, 11, 20), 3)[0], date(2026, 11, 25))
        # Monday 23 is already a banking day, but is only the FIRST counted day.
        self.assertNotEqual(banking_deadline_date(date(2026, 11, 20), 3)[0], date(2026, 11, 23))

    def test_swedish_holidays_and_bank_free_eves_are_excluded(self):
        cases = [
            (date(2026, 4, 2), 2, date(2026, 4, 8)),  # Good Friday/Easter Monday
            (date(2026, 6, 18), 1, date(2026, 6, 22)),  # Midsummer Eve
            (date(2026, 12, 23), 2, date(2026, 12, 29)),  # Christmas
            (date(2026, 12, 30), 2, date(2027, 1, 5)),  # New Year
            (date(2027, 1, 5), 1, date(2027, 1, 7)),  # Epiphany
            (date(2026, 5, 13), 1, date(2026, 5, 15)),  # Ascension
        ]
        for start, days, expected in cases:
            with self.subTest(start=start):
                self.assertEqual(banking_deadline_date(start, days)[0], expected)

    def test_start_day_is_excluded_and_zero_rolls_forward(self):
        self.assertEqual(banking_deadline_date(date(2026, 11, 20), 1)[0], date(2026, 11, 23))
        self.assertEqual(banking_deadline_date(date(2026, 11, 21), 1)[0], date(2026, 11, 23))
        self.assertEqual(banking_deadline_date(date(2026, 11, 20), 0)[0], date(2026, 11, 20))
        self.assertEqual(banking_deadline_date(date(2026, 12, 24), 0)[0], date(2026, 12, 28))
        with self.assertRaises(ValueError):
            banking_deadline_date(date(2026, 11, 20), -1)

    def test_returned_target_contains_exactly_the_requested_bank_days(self):
        for year in (2026, 2027, 2028):
            for month in range(1, 13):
                start = date(year, month, 18)
                for days in (1, 3, 5, 10, 30):
                    target = banking_deadline_date(start, days)[0]
                    actual = sum(is_swedish_banking_day(start + timedelta(days=i))
                                 for i in range(1, (target - start).days + 1))
                    self.assertEqual(actual, days)
                    self.assertTrue(is_swedish_banking_day(target))

    def test_explanation_reasons_are_localized_and_not_duplicated(self):
        target, raw, reasons = banking_deadline_date(date(2026, 12, 23), 7, language='en')
        self.assertGreater(target, raw)
        self.assertIn('Christmas Eve', reasons)
        self.assertIn('Saturday', reasons)
        self.assertEqual(len(reasons), len(set(reasons)))


class BankingCountdownIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = load_headless_app(self.root)
        self.app.DB_PATH = self.root / 'banking.sqlite3'
        self.app.JOURNAL_PATH = self.root / 'journal.json'
        self.app.EXPORT_DIR = self.root / 'export'
        self.app.EXPORT_DIR.mkdir(exist_ok=True)
        self.app.init_db()
        self.app.set_language('sv')
        for key in ('p1_days', 'p2_days', 'p3_days', 'payment_deadline_days'):
            self.app.set_setting(key, '3')
        self.row = dict(id=1, invoice_no='BANK-1', customer='Kund AB', amount=1000, paid=0,
                        invoice_date='2026-11-01', due_date='2026-11-20', currency='SEK',
                        p1_date='', p2_date='', p1_snapshot='', p2_snapshot='', reviewed=1,
                        ignored=0, sent_count=0, note='Arbete', template_vendor='', logo_file='',
                        email='customer@example.test', source='', reminder_message='')
        self.addCleanup(self.cleanup)
        for name in ('open_path', 'reveal_file'):
            mock = patch.object(self.app, name)
            mock.start()
            self.addCleanup(mock.stop)

    def cleanup(self):
        self.app.set_language('sv')
        for handler in self.app.logger.handlers[:]:
            self.app.logger.removeHandler(handler)
            handler.close()
        self.temp.cleanup()

    def stage_on(self, day):
        class Clock(date):
            @classmethod
            def today(cls):
                return day
        with patch.object(self.app, 'date', Clock):
            return self.app.next_stage(self.row)

    def test_p1_waits_three_banking_days_even_if_calendar_target_is_a_weekday(self):
        self.assertEqual(self.stage_on(date(2026, 11, 23)), 'Väntar P1')
        self.assertEqual(self.stage_on(date(2026, 11, 24)), 'Väntar P1')
        self.assertEqual(self.stage_on(date(2026, 11, 25)), 'P1 att skapa')
        self.assertEqual(self.row['due_date'], '2026-11-20')

    def test_p2_respects_both_banking_interval_and_saved_printed_deadline(self):
        self.row['p1_date'] = '2026-11-20'
        self.app.set_setting('payment_deadline_days', '5')
        self.row['p1_snapshot'] = self.app.capture_p1_snapshot(self.row, 150, '2026-11-20')
        self.app.set_setting('payment_deadline_days', '1')
        self.assertEqual(self.app.p2_due_date(self.row), date(2026, 11, 27))
        self.assertEqual(self.stage_on(date(2026, 11, 26)), 'Väntar P2')
        self.assertEqual(self.stage_on(date(2026, 11, 27)), 'P2 att skapa')
        self.app.set_setting('p2_days', '6')
        self.assertEqual(self.app.p2_due_date(self.row), date(2026, 11, 30))

    def test_after_p2_wait_is_also_banking_days(self):
        self.row.update(p1_date='2026-11-01', p2_date='2026-11-20')
        self.assertEqual(self.stage_on(date(2026, 11, 23)), 'Väntar – efter P2')
        self.assertEqual(self.stage_on(date(2026, 11, 25)), 'Kronofogden – granska')

    def test_zero_days_does_not_make_a_weekend_a_target(self):
        self.app.set_setting('p1_days', '0')
        self.row['due_date'] = '2026-11-21'
        self.assertEqual(self.stage_on(date(2026, 11, 22)), 'Väntar P1')
        self.assertEqual(self.stage_on(date(2026, 11, 23)), 'P1 att skapa')

    def test_new_deadlines_count_bank_days_despite_old_disabled_roll_setting(self):
        self.app.set_setting('bankday_deadlines', '0')
        terms = self.app.current_reminder_terms(150)
        self.assertEqual(terms['deadline_day_count'], 'banking')
        self.assertEqual(self.app.reminder_deadline_date(date(2026, 11, 20), 3, terms), date(2026, 11, 25))
        self.assertEqual(self.app.reminder_deadline_date(date(2026, 11, 20), 3), date(2026, 11, 25))

    def test_legacy_snapshots_keep_calendar_and_optional_roll_forward_modes(self):
        for terms, expected in (({}, date(2026, 11, 22)),
                                ({'bankday_deadlines': False}, date(2026, 11, 22)),
                                ({'bankday_deadlines': True}, date(2026, 11, 23))):
            with self.subTest(terms=terms):
                self.assertEqual(self.app.reminder_deadline_date(date(2026, 11, 20), 2, terms), expected)
        self.row['p1_date'] = '2026-11-20'
        snapshot = json.loads(self.app.capture_p1_snapshot(self.row, 150, '2026-11-20'))
        snapshot['terms'].pop('deadline_day_count')
        snapshot['terms']['payment_deadline_days'] = '10'
        self.row['p1_snapshot'] = json.dumps(snapshot)
        self.assertEqual(self.app.p2_due_date(self.row), date(2026, 11, 30))

    def test_new_pdf_email_and_snapshot_share_the_same_deadline_in_both_languages(self):
        for lang, expected in (('sv', '25 november 2026'), ('en', '25 November 2026')):
            with self.subTest(lang=lang):
                self.app.set_language(lang)
                snapshot = self.app.capture_p1_snapshot(self.row, 150, '2026-11-20')
                terms = json.loads(snapshot)['terms']
                self.app.set_setting('payment_deadline_days', '30')
                row = dict(self.row, p1_date='2026-11-20', p1_snapshot=snapshot)
                email = self.app.build_reminder_email_content(row, 'P1', ['customer@example.test'])
                self.assertIn(expected, email['body'])
                owner = SimpleNamespace()
                owner.write_pdf = MethodType(self.app.ReminderApp.write_pdf, owner)
                output = self.root / f'{lang}.pdf'
                self.app.ReminderApp.write_letter(owner, row, 'P1', 150,
                    reminder_date=date(2026, 11, 20), output_path=output, reminder_terms=terms)
                with pymupdf.open(output) as pdf:
                    text = ' '.join(page.get_text() for page in pdf)
                self.assertIn(expected, text)
                self.app.set_setting('payment_deadline_days', '3')

    def test_legacy_pdf_and_email_do_not_adopt_the_new_counting_mode(self):
        terms = self.app.current_reminder_terms(150)
        terms.pop('deadline_day_count')  # Pre-0.7.16: calendar days, then roll forward.
        snapshot = json.loads(self.app.capture_p1_snapshot(self.row, 150, '2026-11-20'))
        snapshot['terms'] = terms
        row = dict(self.row, p1_date='2026-11-20', p1_snapshot=json.dumps(snapshot))
        self.app.set_setting('payment_deadline_days', '30')
        self.app.set_setting('bankday_deadlines', '0')
        email = self.app.build_reminder_email_content(row, 'P1', ['customer@example.test'])
        self.assertIn('23 november 2026', email['body'])
        self.assertNotIn('25 november 2026', email['body'])
        owner = SimpleNamespace()
        owner.write_pdf = MethodType(self.app.ReminderApp.write_pdf, owner)
        output = self.root / 'legacy.pdf'
        self.app.ReminderApp.write_letter(owner, row, 'P1', 150,
            reminder_date=date(2026, 11, 20), output_path=output, reminder_terms=terms)
        with pymupdf.open(output) as pdf:
            text = ' '.join(page.get_text() for page in pdf)
        self.assertIn('23 november 2026', text)
        self.assertNotIn('25 november 2026', text)
