import json
import sqlite3
import tempfile
from contextlib import closing
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from reminder_journal import (
    JournalError,
    create_weekly_backup,
    export_journal,
    import_journal,
    record_reminder,
)
from test_database import load_headless_app


class ReminderJournalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temporary.name)
        self.app = load_headless_app(self.workspace)
        self.app.DB_PATH = self.workspace / "journal.sqlite3"
        self.app.JOURNAL_PATH = self.workspace / "reminder_journal.json"
        self.app.JOURNAL_BACKUP_DIR = self.workspace / "backups" / "journal"
        self.app.IMPORT_DIR = self.workspace / "import"
        self.app.EXPORT_DIR = self.workspace / "export"
        self.app.SVG_DIR = self.workspace / "svg"
        self.app.IMPORT_DIR.mkdir(exist_ok=True)
        self.app.EXPORT_DIR.mkdir(exist_ok=True)
        self.app.SVG_DIR.mkdir(exist_ok=True)
        self.app.set_language("sv")
        self.app.init_db()
        # Journal amounts below are the statutory ones.
        self.app.set_setting("fee_model", "statutory")

        def cleanup():
            self.app.set_language("sv")
            for handler in self.app.logger.handlers[:]:
                self.app.logger.removeHandler(handler)
                handler.close()
            self.temporary.cleanup()

        self.addCleanup(cleanup)

    def save_invoice(self, invoice_no="JSON-1001"):
        values = {
            "customer": "JSON Testkund AB",
            "invoice_no": invoice_no,
            "invoice_date": "2026-09-01",
            "due_date": "2000-01-01",
            "template_vendor": "Supplier AB",
            "amount": 1250.0,
            "currency": "SEK",
            "paid": 0,
            "email": "kund@example.test",
            "source": "journal-test",
            "source_hash": "journal-source-" + invoice_no,
            "note": "Original fakturatext",
            "reviewed": 1,
            "logo_file": "supplier.svg",
        }
        self.assertIsNone(self.app.save_invoice_record(values))
        with self.app.connect() as db:
            return db.execute("SELECT * FROM invoices WHERE invoice_no=?", (invoice_no,)).fetchone()

    def owner_for(self, row, result):
        owner = SimpleNamespace(
            choose_reminder_details=lambda record, level: ("", "", "(Ingen logotyp)", ""),
            selected=lambda: row,
            write_letter=Mock(return_value=result),
            refresh=lambda: None,
        )
        for name in ("logo_file_path", "invoice_logo"):
            setattr(owner, name, MethodType(getattr(self.app.ReminderApp, name), owner))
        return owner

    def test_successful_p1_writes_json_and_weekly_backup_only_once(self):
        row = self.save_invoice()
        pdf = self.app.EXPORT_DIR / "paminnelse(1)_JSON-1001.pdf"
        owner = self.owner_for(row, pdf)
        with patch.object(self.app.messagebox, "askyesno", create=True, return_value=True):
            self.app.ReminderApp.make_reminder(owner)

        payload = json.loads(self.app.JOURNAL_PATH.read_text(encoding="utf-8"))
        self.assertEqual(payload["application"], "PayPamin Flow")
        self.assertEqual(len(payload["invoices"]), 1)
        self.assertEqual(len(payload["reminders"]), 1)
        event = payload["reminders"][0]
        self.assertEqual(event["level"], "P1")
        self.assertEqual(event["invoice_no"], "JSON-1001")
        self.assertEqual(event["pdf_name"], pdf.name)
        self.assertEqual(event["terms"]["fee"], 60.0)
        self.assertEqual(event["invoice"]["note"], "Original fakturatext")

        first = create_weekly_backup(
            self.app.DB_PATH, self.app.JOURNAL_PATH, self.app.JOURNAL_BACKUP_DIR,
            now=datetime(2026, 10, 27, tzinfo=timezone.utc),
        )
        second = create_weekly_backup(
            self.app.DB_PATH, self.app.JOURNAL_PATH, self.app.JOURNAL_BACKUP_DIR,
            now=datetime(2026, 10, 28, tzinfo=timezone.utc),
        )
        next_week = create_weekly_backup(
            self.app.DB_PATH, self.app.JOURNAL_PATH, self.app.JOURNAL_BACKUP_DIR,
            now=datetime(2026, 11, 3, tzinfo=timezone.utc),
        )
        self.assertEqual(first.name, "reminder-journal-2026-W44.json")
        self.assertIsNone(second)
        self.assertEqual(next_week.name, "reminder-journal-2026-W45.json")
        self.assertEqual(len(list(self.app.JOURNAL_BACKUP_DIR.glob("*.json"))), 2)

    def test_weekly_backup_archives_import_and_export_once_per_week(self):
        imported = self.app.IMPORT_DIR / "original.pdf"
        imported.write_bytes(b"original invoice")
        nested = self.app.IMPORT_DIR / "nested"
        nested.mkdir()
        (nested / "second.pdf").write_bytes(b"second invoice")
        exported = self.app.EXPORT_DIR / "paminnelse(1)_JSON-1001.pdf"
        exported.write_bytes(b"reminder PDF")
        (self.app.EXPORT_DIR / "empty").mkdir()
        moment = datetime(2026, 10, 27, tzinfo=timezone.utc)

        first = create_weekly_backup(
            self.app.DB_PATH, self.app.JOURNAL_PATH, self.app.JOURNAL_BACKUP_DIR,
            import_dir=self.app.IMPORT_DIR, export_dir=self.app.EXPORT_DIR, now=moment,
        )
        archive_path = self.app.JOURNAL_BACKUP_DIR / "reminder-journal-2026-W44-files.zip"
        self.assertEqual(first.name, "reminder-journal-2026-W44.json")
        with zipfile.ZipFile(archive_path) as archive:
            names = set(archive.namelist())
            self.assertIn("import/original.pdf", names)
            self.assertIn("import/nested/second.pdf", names)
            self.assertIn("export/paminnelse(1)_JSON-1001.pdf", names)
            self.assertIn("export/empty/", names)
            self.assertEqual(archive.read("import/original.pdf"), b"original invoice")
            self.assertEqual(archive.read("export/paminnelse(1)_JSON-1001.pdf"), b"reminder PDF")

        imported.write_bytes(b"changed after weekly backup")
        second = create_weekly_backup(
            self.app.DB_PATH, self.app.JOURNAL_PATH, self.app.JOURNAL_BACKUP_DIR,
            import_dir=self.app.IMPORT_DIR, export_dir=self.app.EXPORT_DIR,
            now=datetime(2026, 10, 28, tzinfo=timezone.utc),
        )
        self.assertIsNone(second)
        with zipfile.ZipFile(archive_path) as archive:
            self.assertEqual(archive.read("import/original.pdf"), b"original invoice")

        archive_path.unlink()
        recreated = create_weekly_backup(
            self.app.DB_PATH, self.app.JOURNAL_PATH, self.app.JOURNAL_BACKUP_DIR,
            import_dir=self.app.IMPORT_DIR, export_dir=self.app.EXPORT_DIR,
            now=datetime(2026, 10, 29, tzinfo=timezone.utc),
        )
        self.assertEqual(recreated, first)
        with zipfile.ZipFile(archive_path) as archive:
            self.assertEqual(archive.read("import/original.pdf"), b"changed after weekly backup")

    def test_failed_pdf_does_not_create_a_reminder_event(self):
        row = self.save_invoice("JSON-FAIL")
        owner = self.owner_for(row, None)
        with patch.object(self.app.messagebox, "askyesno", create=True, return_value=True):
            self.app.ReminderApp.make_reminder(owner)
        self.assertFalse(self.app.JOURNAL_PATH.exists())
        with self.app.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reminder_events").fetchone()[0], 0)

    def test_corrected_invoice_settings_and_learned_zones_are_exported_immediately(self):
        row = self.save_invoice("JSON-CORRECTED")
        self.app.set_setting("p1_days", "9")
        with self.app.connect() as db:
            db.execute(
                "UPDATE invoices SET amount=6563.0,note='Korrigerad fakturatext' WHERE id=?",
                (row["id"],),
            )
            db.execute("INSERT INTO vendor_logos(vendor,logo_file,org_number,bankgiro_number) VALUES('supplier ab','supplier.svg','5561234567','12345678')")
            db.execute("INSERT INTO pdf_zones(vendor,field,page_index,x0,y0,x1,y1,samples) VALUES('supplier ab','amount',0,0.1,0.2,0.3,0.4,1)")
            db.execute("INSERT INTO pdf_zones(vendor,field,page_index,x0,y0,x1,y1,samples) VALUES('supplier ab','note',0,0.5,0.6,0.7,0.8,1)")
            db.execute("INSERT INTO pdf_zone_samples(vendor,field,page_index,x0,y0,x1,y1,created) VALUES('supplier ab','amount',0,0.1,0.2,0.3,0.4,'2026-10-29')")

        self.assertTrue(self.app.refresh_json_journal())
        payload = json.loads(self.app.JOURNAL_PATH.read_text(encoding="utf-8"))
        invoice = next(item for item in payload["invoices"] if item["invoice_no"] == "JSON-CORRECTED")
        self.assertEqual(invoice["amount"], 6563.0)
        self.assertEqual(invoice["note"], "Korrigerad fakturatext")
        self.assertEqual(payload["settings"]["p1_days"], "9")
        self.assertEqual({zone["field"] for zone in payload["pdf_zones"]}, {"amount", "note"})
        self.assertEqual(len(payload["pdf_zone_samples"]), 1)
        self.assertEqual(payload["vendor_logos"][0]["logo_file"], "supplier.svg")
        self.assertEqual(payload["vendor_logos"][0]["org_number"], "5561234567")
        self.assertEqual(payload["vendor_logos"][0]["bankgiro_number"], "12345678")

    def test_marking_invoice_paid_refreshes_json_immediately(self):
        row = self.save_invoice("JSON-PAID")
        owner = SimpleNamespace(selected=lambda: row, refresh=lambda: None)
        self.app.ReminderApp.mark_invoice_paid(owner)
        payload = json.loads(self.app.JOURNAL_PATH.read_text(encoding="utf-8"))
        invoice = next(item for item in payload["invoices"] if item["invoice_no"] == "JSON-PAID")
        self.assertEqual(invoice["paid"], invoice["amount"])
        self.assertEqual(invoice["paid_before_marking"], 0.0)
        self.assertEqual(invoice["paid_marked_source"], "manual")
        self.assertTrue(invoice["paid_marked_at"])

    def test_json_refresh_failure_is_reported(self):
        with patch.object(self.app, "export_reminder_journal", side_effect=JournalError("synthetic write failure")), patch.object(
            self.app.messagebox, "showwarning", create=True
        ) as warning:
            self.assertFalse(self.app.refresh_json_journal(parent="parent"))
        warning.assert_called_once()
        self.assertEqual(warning.call_args.kwargs["parent"], "parent")
        self.assertIn("synthetic write failure", warning.call_args.args[1])

    def test_import_after_reinstall_restores_data_and_repeated_import_is_deduplicated(self):
        row = self.save_invoice()
        self.app.set_setting("fee", "175")
        self.app.set_setting("language", "en")
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET p1_date='2026-10-20',sent_count=1,p1_draft_date='2026-10-21',p2_draft_date='2026-10-25',p1_sent_date='2026-10-22',p2_sent_date='2026-10-26',paid=1250,paid_before_marking=125,paid_marked_at='2026-10-27T10:00:00',paid_marked_source='manual' WHERE id=?", (row["id"],))
            db.execute("INSERT INTO vendor_logos(vendor,logo_file,org_number,bankgiro_number) VALUES('supplier ab','supplier.svg','5561234567','12345678')")
            db.execute("INSERT INTO pdf_zones(vendor,field,page_index,x0,y0,x1,y1,samples) VALUES('supplier ab','amount',0,1,2,3,4,2)")
            db.execute("INSERT INTO pdf_zone_samples(vendor,field,page_index,x0,y0,x1,y1,created) VALUES('supplier ab','amount',0,1,2,3,4,'2026-10-20')")
        record_reminder(
            self.app.DB_PATH, self.app.JOURNAL_PATH, row["id"], "P1", "2026-10-20",
            175.0, {"fee": 175.0, "objection_days": "5", "payment_deadline_days": "5"},
            "en", "supplier.svg", "reminder-1001.pdf",
        )

        target_db = self.workspace / "reinstalled.sqlite3"
        target_json = self.workspace / "reinstalled.json"
        self.app.DB_PATH = target_db
        self.app.init_db()
        result = import_journal(target_db, target_json, self.app.JOURNAL_PATH)
        self.assertEqual(result.invoices_added, 1)
        self.assertEqual(result.reminders_added, 1)
        again = import_journal(target_db, target_json, self.app.JOURNAL_PATH)
        self.assertEqual(again.invoices_added, 0)
        self.assertEqual(again.invoices_merged, 1)
        self.assertEqual(again.reminders_added, 0)
        self.assertEqual(again.reminders_skipped, 1)

        with closing(sqlite3.connect(target_db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM invoices").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reminder_events").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='fee'").fetchone()[0], "175")
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='language'").fetchone()[0], "en")
            self.assertEqual(db.execute("SELECT p1_date,sent_count FROM invoices").fetchone(), ("2026-10-20", 1))
            self.assertEqual(
                db.execute("SELECT paid,paid_before_marking,paid_marked_at,paid_marked_source FROM invoices").fetchone(),
                (1250.0, 125.0, "2026-10-27T10:00:00", "manual"),
            )
            self.assertEqual(
                db.execute("SELECT p1_draft_date,p2_draft_date,p1_sent_date,p2_sent_date FROM invoices").fetchone(),
                ("2026-10-21", "2026-10-25", "2026-10-22", "2026-10-26"),
            )
            self.assertEqual(
                db.execute("SELECT logo_file,org_number,bankgiro_number FROM vendor_logos").fetchone(),
                ("supplier.svg", "5561234567", "12345678"),
            )
            self.assertEqual(db.execute("SELECT samples FROM pdf_zones").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pdf_zone_samples").fetchone()[0], 1)
        restored = json.loads(target_json.read_text(encoding="utf-8"))
        self.assertEqual(len(restored["reminders"]), 1)
        self.assertEqual(restored["reminders"][0]["language"], "en")

    def test_legacy_template_journal_does_not_erase_local_matching_identifiers(self):
        self.save_invoice("JSON-OLD-TEMPLATE")
        self.app.refresh_json_journal()
        payload = json.loads(self.app.JOURNAL_PATH.read_text(encoding="utf-8"))
        payload["vendor_logos"] = [{"vendor": "Supplier AB", "logo_file": "journal.svg"}]
        old_journal = self.workspace / "old-template.json"
        old_journal.write_text(json.dumps(payload), encoding="utf-8")
        target_db = self.workspace / "old-template.sqlite3"
        target_json = self.workspace / "old-template-restored.json"
        self.app.DB_PATH = target_db
        self.app.init_db()
        with self.app.connect() as db:
            db.execute(
                "INSERT INTO vendor_logos(vendor,logo_file,org_number,bankgiro_number) VALUES(?,?,?,?)",
                ("supplier ab", "local.svg", "5561234567", "12345678"),
            )
        import_journal(target_db, target_json, old_journal)
        with closing(sqlite3.connect(target_db)) as db:
            row = db.execute(
                "SELECT logo_file,org_number,bankgiro_number FROM vendor_logos"
            ).fetchone()
        self.assertEqual(row, ("journal.svg", "5561234567", "12345678"))

    def test_pre_status_journal_restores_with_empty_undo_and_email_fields(self):
        self.save_invoice("JSON-OLD-EMAIL-STATUS")
        self.app.refresh_json_journal()
        payload = json.loads(self.app.JOURNAL_PATH.read_text(encoding="utf-8"))
        for column in (
            "p1_draft_date", "p2_draft_date", "p1_sent_date", "p2_sent_date",
            "paid_before_marking", "paid_marked_at", "paid_marked_source",
        ):
            payload["invoices"][0].pop(column)
        old_journal = self.workspace / "old-email-status.json"
        old_journal.write_text(json.dumps(payload), encoding="utf-8")
        target_db = self.workspace / "old-email-status.sqlite3"
        target_json = self.workspace / "old-email-status-restored.json"
        self.app.DB_PATH = target_db
        self.app.init_db()
        result = import_journal(target_db, target_json, old_journal)
        self.assertEqual(result.invoices_added, 1)
        with closing(sqlite3.connect(target_db)) as db:
            restored = db.execute(
                "SELECT p1_draft_date,p2_draft_date,p1_sent_date,p2_sent_date FROM invoices"
            ).fetchone()
            paid_undo = db.execute(
                "SELECT paid_before_marking,paid_marked_at,paid_marked_source FROM invoices"
            ).fetchone()
        self.assertEqual(restored, ("", "", "", ""))
        self.assertEqual(paid_undo, (None, "", ""))

    def test_p2_snapshot_is_included_and_restored_after_reinstall(self):
        row = self.save_invoice("JSON-P2-SNAPSHOT")
        snapshot = self.app.capture_reminder_snapshot(row, 175.0, "2026-10-25", "P2")
        with self.app.connect() as db:
            db.execute(
                "UPDATE invoices SET p1_date='2026-10-20',p2_date='2026-10-25',"
                "sent_count=2,p2_snapshot=? WHERE id=?", (snapshot, row["id"]),
            )
        export_journal(self.app.DB_PATH, self.app.JOURNAL_PATH)
        source = json.loads(self.app.JOURNAL_PATH.read_text(encoding="utf-8"))
        self.assertEqual(source["invoices"][0]["p2_snapshot"], snapshot)
        p2_event = next(event for event in source["reminders"] if event["level"] == "P2")
        self.assertEqual(p2_event["terms"]["fee"], 175.0)

        target_db = self.workspace / "reinstalled-p2.sqlite3"
        target_json = self.workspace / "reinstalled-p2.json"
        self.app.DB_PATH = target_db
        self.app.init_db()
        import_journal(target_db, target_json, self.app.JOURNAL_PATH)

        with closing(sqlite3.connect(target_db)) as db:
            restored = db.execute(
                "SELECT p1_date,p2_date,sent_count,p2_snapshot FROM invoices"
            ).fetchone()
        self.assertEqual(restored, ("2026-10-20", "2026-10-25", 2, snapshot))
        restored_json = json.loads(target_json.read_text(encoding="utf-8"))
        self.assertEqual(restored_json["invoices"][0]["p2_snapshot"], snapshot)

    def test_legacy_p1_and_p2_dates_are_included_without_event_rows(self):
        row = self.save_invoice("JSON-LEGACY")
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET p1_date='2026-10-01',p2_date='2026-10-10',sent_count=2 WHERE id=?", (row["id"],))
        export_journal(self.app.DB_PATH, self.app.JOURNAL_PATH)
        payload = json.loads(self.app.JOURNAL_PATH.read_text(encoding="utf-8"))
        self.assertEqual({event["level"] for event in payload["reminders"]}, {"P1", "P2"})
        self.assertTrue(all(event["origin"] == "legacy" for event in payload["reminders"]))

    def test_missing_legacy_snapshots_are_normal_but_corrupt_json_is_reported(self):
        import reminder_journal
        for raw in (None, '', '   '):
            with self.subTest(raw=raw), patch.object(reminder_journal,'report_fault') as fault:
                events=list(reminder_journal._legacy_events([{'p1_date':'2026-01-01','p1_snapshot':raw}],{}))
                self.assertEqual(len(events),1)
                fault.assert_not_called()
        with patch.object(reminder_journal,'report_fault') as fault:
            events=list(reminder_journal._legacy_events([{'p1_date':'2026-01-01','p1_snapshot':'broken-json'}],{}))
            self.assertEqual(len(events),1)
            fault.assert_called_once()

    def test_invalid_import_does_not_replace_existing_data(self):
        row = self.save_invoice("JSON-SAFE")
        bad = self.workspace / "bad.json"
        bad.write_text("not json", encoding="utf-8")
        with self.assertRaises(JournalError):
            import_journal(self.app.DB_PATH, self.workspace / "new.json", bad)
        with self.app.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM invoices").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT invoice_no FROM invoices").fetchone()[0], row["invoice_no"])

    def test_scheduler_reschedules_weekly_journal_job(self):
        scheduled = []
        fake = SimpleNamespace(
            _quitting=False,
            _run_scheduled_journal_backup="next-journal-backup",
            after=lambda delay, callback: scheduled.append((delay, callback)),
        )
        with patch.object(self.app, "create_weekly_journal_backup", return_value=None) as backup:
            self.app.ReminderApp._run_scheduled_journal_backup(fake)
        backup.assert_called_once_with(
            self.app.DB_PATH, self.app.JOURNAL_PATH, self.app.JOURNAL_BACKUP_DIR,
            import_dir=self.app.IMPORT_DIR, export_dir=self.app.EXPORT_DIR,
        )
        self.assertEqual(scheduled, [(self.app.JOURNAL_BACKUP_INTERVAL_MS, "next-journal-backup")])

    def test_syntax_damaged_mirror_is_preserved_and_rebuilt_from_checked_database(self):
        row = self.save_invoice()
        record_reminder(self.app.DB_PATH, self.app.JOURNAL_PATH, row['id'], 'P1',
                        '2026-11-20', 150, {'fee': 150}, 'sv', '', 'p1.pdf')
        with self.app.connect() as db:
            before = [tuple(item) for item in db.execute('SELECT * FROM invoices')]
        for damage in (b'{"reminders": [', b'\xff\xfe\xff'):
            with self.subTest(damage=damage):
                self.app.JOURNAL_PATH.write_bytes(damage)
                export_journal(self.app.DB_PATH, self.app.JOURNAL_PATH)
                recovered = json.loads(self.app.JOURNAL_PATH.read_text())
                self.assertEqual(recovered['invoices'][0]['invoice_no'], row['invoice_no'])
                self.assertEqual(recovered['reminders'][0]['level'], 'P1')
                backups = list(self.workspace.glob('reminder_journal.json.damaged-*.json'))
                self.assertTrue(any(path.read_bytes() == damage for path in backups))
                with self.app.connect() as db:
                    self.assertEqual([tuple(item) for item in db.execute('SELECT * FROM invoices')], before)
        # A healthy export does not keep generating diagnostic copies.
        export_journal(self.app.DB_PATH, self.app.JOURNAL_PATH)
        self.assertEqual(len(list(self.workspace.glob('reminder_journal.json.damaged-*.json'))), 2)

    def test_recovery_refuses_unknown_formats_oversize_and_read_errors(self):
        import reminder_journal as journal
        self.save_invoice()
        for payload in ({'application': 'Other app'}, {'format': 999}, []):
            original = json.dumps(payload).encode()
            self.app.JOURNAL_PATH.write_bytes(original)
            with self.assertRaises(JournalError):
                export_journal(self.app.DB_PATH, self.app.JOURNAL_PATH)
            self.assertEqual(self.app.JOURNAL_PATH.read_bytes(), original)
        self.app.JOURNAL_PATH.write_bytes(b'{' * 30)
        with patch.object(journal, 'MAX_JOURNAL_BYTES', 10), self.assertRaises(JournalError):
            export_journal(self.app.DB_PATH, self.app.JOURNAL_PATH)
        with patch.object(journal, '_read_json', side_effect=JournalError('Permission denied')), self.assertRaises(JournalError):
            export_journal(self.app.DB_PATH, self.app.JOURNAL_PATH)
        self.assertEqual(list(self.workspace.glob('*.damaged-*')), [])

    def test_recovery_refuses_incomplete_or_damaged_databases_without_changing_mirror(self):
        for contents in (b'', b'not sqlite'):
            bad_db = self.workspace / 'bad.sqlite3'
            bad_db.write_bytes(contents)
            self.app.JOURNAL_PATH.write_bytes(b'{broken')
            with self.assertRaises(JournalError):
                export_journal(bad_db, self.app.JOURNAL_PATH)
            self.assertEqual(self.app.JOURNAL_PATH.read_bytes(), b'{broken')
        self.assertEqual(list(self.workspace.glob('*.damaged-*')), [])

    def test_damaged_event_history_does_not_get_erased_by_mirror_recovery(self):
        self.save_invoice()
        with self.app.connect() as db:
            db.execute("INSERT INTO reminder_events VALUES(?,?,?,?,?,?,?,?)",
                       ('bad', 1, 'JSON-1001', '', 'P1', '2026-11-20', '', '{bad'))
        self.app.JOURNAL_PATH.write_bytes(b'{broken')
        with self.assertRaises(JournalError):
            export_journal(self.app.DB_PATH, self.app.JOURNAL_PATH)
        self.assertEqual(self.app.JOURNAL_PATH.read_bytes(), b'{broken')
        self.assertEqual(list(self.workspace.glob('*.damaged-*')), [])

    def test_failed_preservation_prevents_recovery(self):
        import reminder_journal as journal
        self.save_invoice()
        self.app.JOURNAL_PATH.write_bytes(b'{broken')
        with patch.object(journal.tempfile, 'mkstemp', side_effect=PermissionError('read only')):
            with self.assertRaises(OSError):
                export_journal(self.app.DB_PATH, self.app.JOURNAL_PATH)
        self.assertEqual(self.app.JOURNAL_PATH.read_bytes(), b'{broken')

    def test_failed_replacement_keeps_both_original_and_preserved_copy(self):
        import reminder_journal as journal
        self.save_invoice()
        self.app.JOURNAL_PATH.write_bytes(b'{broken')
        with patch.object(journal, '_write_payload', side_effect=JournalError('disk full')):
            with self.assertRaises(JournalError):
                export_journal(self.app.DB_PATH, self.app.JOURNAL_PATH)
        self.assertEqual(self.app.JOURNAL_PATH.read_bytes(), b'{broken')
        backups = list(self.workspace.glob('*.damaged-*'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b'{broken')


if __name__ == "__main__":
    unittest.main()
