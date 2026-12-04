import sys
import tempfile
import types
import unittest
from datetime import date
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

import fitz

from test_database import load_headless_app


class ReminderEditingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temporary.name)
        self.app = load_headless_app(self.workspace)
        reveal = patch.object(self.app, "reveal_file")
        self.reveal_file = reveal.start()
        self.addCleanup(reveal.stop)
        self.app.DB_PATH = self.workspace / "reminder-editing.sqlite3"
        self.app.EXPORT_DIR = self.workspace / "export"
        self.app.SVG_DIR = self.workspace / "svg"
        self.app.EXPORT_DIR.mkdir(exist_ok=True)
        self.app.SVG_DIR.mkdir(exist_ok=True)
        self.app.set_language("sv")
        self.app.init_db()
        # Editing is checked against the statutory amounts.
        self.app.set_setting("fee_model", "statutory")
        for filename in ("old.svg", "new.svg"):
            (self.app.SVG_DIR / filename).write_text(f"<svg>{filename}</svg>", encoding="utf-8")
        self.owner = SimpleNamespace(
            choose_reminder_details=lambda record, level: ("old.svg", str((self.app.SVG_DIR / "old.svg").resolve()), "old.svg", ""),
        )
        for name in ("logo_file_path", "invoice_logo"):
            setattr(self.owner, name, MethodType(getattr(self.app.ReminderApp, name), self.owner))
        self.owner.update_reminder_logo = MethodType(self.app.ReminderApp.update_reminder_logo, self.owner)
        self.original_date = date(2026, 10, 1)

        def cleanup():
            self.app.set_language("sv")
            for handler in self.app.logger.handlers[:]:
                self.app.logger.removeHandler(handler)
                handler.close()
            self.temporary.cleanup()

        self.addCleanup(cleanup)

    def save_p1(self):
        values = {
            "customer": "P1 Testkund AB",
            "invoice_no": "P1-1001",
            "invoice_date": "2026-09-01",
            "due_date": "2026-09-15",
            "template_vendor": "Supplier AB",
            "amount": 1000.0,
            "currency": "SEK",
            "paid": 0,
            "email": "",
            "source": "p1-edit-test",
            "source_hash": "unique-p1-edit-source",
            "note": "",
            "reviewed": 1,
            "logo_file": "old.svg",
        }
        self.assertIsNone(self.app.save_invoice_record(values))
        with self.app.connect() as db:
            db.execute(
                "UPDATE invoices SET p1_date=?,p2_date=?,sent_count=2 WHERE invoice_no=?",
                (self.original_date.isoformat(), "2026-10-10", "P1-1001"),
            )
            row = db.execute("SELECT * FROM invoices WHERE invoice_no='P1-1001'").fetchone()
        original_path = self.app.reminder_file_path(row, "P1", self.original_date, "paminnelse")
        original_path.write_bytes(b"original P1")
        return row, original_path

    def save_p2(self, with_snapshot=True, archived=False):
        row, _ = self.save_p1()
        p2_date = date(2026, 10, 10)
        snapshot = ""
        if with_snapshot:
            snapshot = self.app.capture_reminder_snapshot(row, 150.0, p2_date.isoformat(), "P2")
            with self.app.connect() as db:
                db.execute("UPDATE invoices SET p2_snapshot=? WHERE id=?", (snapshot, row["id"]))
                row = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        original_path = self.app.reminder_file_path(row, "P2", p2_date, "paminnelse")
        if archived:
            original_path = original_path.parent / self.app.ARCHIVE_FOLDER_NAME / original_path.name
            original_path.parent.mkdir(exist_ok=True)
        original_path.write_bytes(b"original P2")
        return row, original_path, snapshot

    def test_missing_p1_pdf_can_be_recreated_without_new_reminder_history(self):
        row, original_path = self.save_p1()
        snapshot = self.app.capture_p1_snapshot(row, 150.0, self.original_date.isoformat())
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET p1_snapshot=? WHERE id=?", (snapshot, row["id"]))
            row = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.assertFalse(self.app.p1_file_missing(row))
        original_path.unlink()
        self.assertTrue(self.app.p1_file_missing(row))

        self.owner.selected = lambda: row
        self.owner.refresh = Mock()
        self.owner.write_letter = Mock(return_value=original_path)
        self.owner.update_p1_logo = MethodType(self.app.ReminderApp.update_p1_logo, self.owner)
        self.owner.recreate_p1 = MethodType(self.app.ReminderApp.recreate_p1, self.owner)
        with (
            patch.object(self.app.messagebox, "askyesno", create=True, return_value=True) as confirm,
            patch.object(self.app.messagebox, "showinfo", create=True),
        ):
            result = self.app.ReminderApp.make_reminder(self.owner)

        self.assertEqual(result, original_path)
        self.assertIn("saknas", confirm.call_args.args[1])
        args, kwargs = self.owner.write_letter.call_args
        self.assertEqual(args[1], "P1")
        self.assertEqual(kwargs["reminder_date"], self.original_date)
        self.assertIsNone(kwargs["output_path"])
        with self.app.connect() as db:
            saved = db.execute(
                "SELECT p1_date,p2_date,sent_count,p1_snapshot,logo_file FROM invoices WHERE id=?",
                (row["id"],),
            ).fetchone()
        self.assertEqual(tuple(saved), (self.original_date.isoformat(), "2026-10-10", 2, snapshot, "old.svg"))

    def test_recreated_p1_uses_the_logo_stored_in_its_snapshot(self):
        """A later P2 may use another logo; the recreated P1 keeps its own."""
        row, original_path = self.save_p1()
        snapshot = self.app.capture_p1_snapshot(row, 150.0, self.original_date.isoformat())
        with self.app.connect() as db:
            db.execute(
                "UPDATE invoices SET p1_snapshot=?,logo_file='new.svg' WHERE id=?",
                (snapshot, row["id"]),
            )
            row = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        original_path.unlink()

        self.owner.selected = lambda: row
        self.owner.refresh = Mock()
        self.owner.write_letter = Mock(return_value=original_path)
        self.owner.update_p1_logo = MethodType(self.app.ReminderApp.update_p1_logo, self.owner)
        self.owner.recreate_p1 = MethodType(self.app.ReminderApp.recreate_p1, self.owner)
        with (
            patch.object(self.app.messagebox, "askyesno", create=True, return_value=True),
            patch.object(self.app.messagebox, "showinfo", create=True),
        ):
            result = self.app.ReminderApp.make_reminder(self.owner)

        self.assertEqual(result, original_path)
        args, _kwargs = self.owner.write_letter.call_args
        self.assertEqual(args[0]["logo_file"], "old.svg")
        self.assertEqual(args[3], str((self.app.SVG_DIR / "old.svg").resolve()))

    def test_replacement_logo_regenerates_original_p1_without_changing_history(self):
        row, original_path = self.save_p1()
        self.app.set_language("en")
        self.owner.write_letter = Mock(return_value=original_path)

        result = self.app.ReminderApp.update_p1_logo(self.owner, row, "new.svg")

        self.assertEqual(result, original_path)
        args, kwargs = self.owner.write_letter.call_args
        updated, level, fee, logo_path = args
        self.assertEqual(updated["logo_file"], "new.svg")
        # No snapshot exists, so the lawful default for a consumer applies.
        self.assertEqual((level, fee), ("P1", 60.0))
        self.assertEqual(logo_path, str((self.app.SVG_DIR / "new.svg").resolve()))
        self.assertEqual(kwargs["reminder_date"], self.original_date)
        self.assertNotIn("interest_rate", kwargs["reminder_terms"])
        self.assertEqual(kwargs["output_path"], original_path)
        with self.app.connect() as db:
            saved = db.execute("SELECT logo_file,p1_date,p2_date,sent_count FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.assertEqual(tuple(saved), ("new.svg", "2026-10-01", "2026-10-10", 2))

        with self.app.connect() as db:
            snapshot = db.execute("SELECT p1_snapshot FROM invoices WHERE id=?", (row["id"],)).fetchone()[0]
        self.assertIsNotNone(self.app.read_p1_snapshot(snapshot))
        self.assertNotIn("interest_rate", self.app.read_p1_snapshot(snapshot)["terms"])

    def test_logo_edit_uses_original_snapshot_terms_row_and_language(self):
        row, original_path = self.save_p1()
        self.app.reminder_file_path(row, "P1", self.original_date, "reminder").write_bytes(b"other language PDF")
        snapshot = self.app.capture_p1_snapshot(row, 150.0, self.original_date.isoformat())
        with self.app.connect() as db:
            db.execute(
                "UPDATE invoices SET p1_snapshot=?,amount=9000,paid=100,customer='Changed after P1' WHERE id=?",
                (snapshot, row["id"]),
            )
            row = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.app.set_setting("fee", "999")
        self.app.set_setting("objection_days", "30")
        self.app.set_setting("payment_deadline_days", "30")
        self.app.set_language("en")
        languages = []

        def write_letter(*args, **kwargs):
            languages.append(self.app.get_language())
            return original_path

        self.owner.write_letter = Mock(side_effect=write_letter)
        result = self.app.ReminderApp.update_p1_logo(self.owner, row, "new.svg")

        self.assertEqual(result, original_path)
        args, kwargs = self.owner.write_letter.call_args
        updated, _, fee, _ = args
        self.assertEqual(updated["customer"], "P1 Testkund AB")
        self.assertEqual(updated["amount"], 1000.0)
        self.assertEqual(updated["paid"], 0)
        self.assertEqual(fee, 150.0)
        for key, value in {
            "fee": 150.0,
            "objection_days": "5",
            "payment_deadline_days": "5",
            "customer_type": "private",
            "fee_kind": "reminder_fee",
            "currency": "SEK",
        }.items():
            self.assertEqual(kwargs["reminder_terms"][key], value)
        self.assertEqual(kwargs["output_path"], original_path)
        self.assertEqual(languages, ["sv"])
        self.assertEqual(self.app.get_language(), "en")
        with self.app.connect() as db:
            saved = db.execute("SELECT amount,paid,customer,p2_date,sent_count,p1_snapshot FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.assertEqual(tuple(saved[:5]), (9000.0, 100.0, "Changed after P1", "2026-10-10", 2))
        self.assertEqual(saved["p1_snapshot"], snapshot)

    def test_failed_p1_regeneration_keeps_previous_logo_and_history(self):
        row, _ = self.save_p1()
        self.owner.write_letter = Mock(return_value=None)

        result = self.app.ReminderApp.update_p1_logo(self.owner, row, "new.svg")

        self.assertIsNone(result)
        with self.app.connect() as db:
            saved = db.execute("SELECT logo_file,p1_date,p2_date,sent_count FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.assertEqual(tuple(saved), ("old.svg", "2026-10-01", "2026-10-10", 2))

    def test_p2_logo_edit_uses_snapshot_terms_language_and_archived_path(self):
        row, original_path, snapshot = self.save_p2(archived=True)
        with self.app.connect() as db:
            db.execute(
                "UPDATE invoices SET amount=9000,paid=100,customer='Changed after P2' WHERE id=?",
                (row["id"],),
            )
            row = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.app.set_setting("fee", "999")
        self.app.set_setting("objection_days", "30")
        self.app.set_setting("payment_deadline_days", "30")
        self.app.set_language("en")
        languages = []

        def write_letter(*args, **kwargs):
            languages.append(self.app.get_language())
            return original_path

        self.owner.write_letter = Mock(side_effect=write_letter)
        result = self.app.ReminderApp.update_p2_logo(self.owner, row, "new.svg")

        self.assertEqual(result, original_path)
        args, kwargs = self.owner.write_letter.call_args
        updated, level, fee, logo_path = args
        self.assertEqual(updated["customer"], "P1 Testkund AB")
        self.assertEqual(updated["amount"], 1000.0)
        self.assertEqual(updated["paid"], 0)
        self.assertEqual((level, fee), ("P2", 150.0))
        self.assertEqual(logo_path, str((self.app.SVG_DIR / "new.svg").resolve()))
        self.assertEqual(kwargs["reminder_date"], date(2026, 10, 10))
        self.assertEqual(kwargs["output_path"], original_path)
        for key, value in {
            "fee": 150.0,
            "objection_days": "5",
            "payment_deadline_days": "5",
            "customer_type": "private",
            "fee_kind": "reminder_fee",
            "currency": "SEK",
        }.items():
            self.assertEqual(kwargs["reminder_terms"][key], value)
        self.assertEqual(languages, ["sv"])
        self.assertEqual(self.app.get_language(), "en")
        with self.app.connect() as db:
            saved = db.execute(
                "SELECT amount,paid,customer,logo_file,p1_date,p2_date,sent_count,p2_snapshot "
                "FROM invoices WHERE id=?", (row["id"],),
            ).fetchone()
            event_count = db.execute("SELECT COUNT(*) FROM reminder_events").fetchone()[0]
        self.assertEqual(tuple(saved)[:-1], (
            9000.0, 100.0, "Changed after P2", "new.svg", "2026-10-01", "2026-10-10", 2,
        ))
        self.assertEqual(saved["p2_snapshot"], snapshot)
        self.assertEqual(event_count, 0)

    def test_legacy_p2_edit_freezes_snapshot_without_changing_history(self):
        row, original_path, _ = self.save_p2(with_snapshot=False)
        self.owner.write_letter = Mock(return_value=original_path)

        result = self.app.ReminderApp.update_p2_logo(self.owner, row, "new.svg")

        self.assertEqual(result, original_path)
        with self.app.connect() as db:
            saved = db.execute(
                "SELECT p1_date,p2_date,sent_count,p2_snapshot,logo_file FROM invoices WHERE id=?",
                (row["id"],),
            ).fetchone()
        self.assertEqual(tuple(saved)[:3], ("2026-10-01", "2026-10-10", 2))
        self.assertEqual(saved["logo_file"], "new.svg")
        snapshot = self.app.read_reminder_snapshot(saved["p2_snapshot"])
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["row"]["p2_date"], "2026-10-10")
        # A reminder without a snapshot keeps the lawful consumer fee of 60 kr.
        self.assertEqual(snapshot["terms"]["fee"], 60.0)
        self.assertNotIn("p2_snapshot", snapshot["row"])

    def test_p2_edit_atomically_replaces_existing_pdf_with_original_date(self):
        row, original_path, _ = self.save_p2()
        self.owner.write_pdf = Mock(
            side_effect=lambda path, *args: Path(path).write_bytes(b"replacement P2")
        )
        self.owner.write_letter = MethodType(self.app.ReminderApp.write_letter, self.owner)

        with patch.object(self.app, "open_path", return_value=True):
            result = self.app.ReminderApp.update_p2_logo(self.owner, row, "new.svg")

        self.assertEqual(result, original_path)
        self.assertEqual(original_path.read_bytes(), b"replacement P2")
        args = self.owner.write_pdf.call_args.args
        self.assertEqual(args[2], "P2")
        self.assertEqual(args[4], date(2026, 10, 10))
        self.assertNotEqual(args[0], original_path)
        self.assertFalse(args[0].exists())
        self.assertEqual(list(self.app.EXPORT_DIR.glob(".paypamin-reminder-*")), [])

    def test_failed_p2_regeneration_preserves_pdf_logo_snapshot_and_history(self):
        row, original_path, snapshot = self.save_p2()
        self.owner.write_letter = Mock(return_value=None)

        result = self.app.ReminderApp.update_p2_logo(self.owner, row, "new.svg")

        self.assertIsNone(result)
        self.assertEqual(original_path.read_bytes(), b"original P2")
        with self.app.connect() as db:
            saved = db.execute(
                "SELECT logo_file,p1_date,p2_date,sent_count,p2_snapshot FROM invoices WHERE id=?",
                (row["id"],),
            ).fetchone()
        self.assertEqual(tuple(saved), ("old.svg", "2026-10-01", "2026-10-10", 2, snapshot))

    def test_invoice_without_p2_is_not_regenerated(self):
        row, _, _ = self.save_p2()
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET p2_date='',p2_snapshot='' WHERE id=?", (row["id"],))
            row = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.owner.write_letter = Mock()
        self.assertIsNone(self.app.ReminderApp.update_p2_logo(self.owner, row, "new.svg"))
        self.owner.write_letter.assert_not_called()

    def test_broken_svg_is_a_visible_error_and_preserves_previous_pdf(self):
        row, original_path = self.save_p1()
        fake = SimpleNamespace(
            write_pdf=Mock(side_effect=self.app.LogoEmbedError("SVG kunde inte läsas")),
        )
        with patch.object(self.app, "open_path"), patch.object(self.app.messagebox, "showerror", create=True) as error:
            result = self.app.ReminderApp.write_letter(
                fake, row, "P1", 150.0, self.app.SVG_DIR / "broken.svg",
                reminder_date=self.original_date, output_path=original_path,
            )
        self.assertIsNone(result)
        self.assertEqual(original_path.read_bytes(), b"original P1")
        self.assertEqual(error.call_args.args[0], "Logotypen kunde inte användas")
        self.assertEqual(list(self.app.EXPORT_DIR.glob(".paypamin-reminder-*")), [])

    def test_svg_parser_errors_are_not_silently_ignored(self):
        fake_svglib = types.ModuleType("svglib")
        fake_parser = types.ModuleType("svglib.svglib")
        fake_parser.svg2rlg = Mock(side_effect=ValueError("malformed SVG"))
        fake_svglib.svglib = fake_parser
        with patch.dict(sys.modules, {"svglib": fake_svglib, "svglib.svglib": fake_parser}):
            with self.assertRaises(self.app.LogoEmbedError) as raised:
                self.app.load_svg_drawing(self.app.SVG_DIR / "old.svg")
        self.assertIn("kunde inte läsas", str(raised.exception))
        with self.assertRaises(self.app.LogoEmbedError):
            self.app.load_svg_drawing(self.app.SVG_DIR / "missing.svg")

    def write_note_pdf(self, row, note, path):
        record = dict(row)
        record["note"] = note
        self.app.ReminderApp.write_pdf(
            self.owner, path, record, "P1", 150.0, self.original_date,
            1000.0, 1150.0, "", "",
        )

    def specification_y(self, path):
        with fitz.open(path) as document:
            matches = document[0].search_for("Specifikation")
            self.assertTrue(matches)
            return matches[0].y0

    def pdf_text(self, path):
        with fitz.open(path) as document:
            return "\n".join(page.get_text() for page in document)

    def test_empty_note_omits_reference_row_and_its_space(self):
        row, _ = self.save_p1()
        empty = self.workspace / "empty-note.pdf"
        whitespace = self.workspace / "whitespace-note.pdf"
        with_note = self.workspace / "present-note.pdf"
        self.write_note_pdf(row, "", empty)
        self.write_note_pdf(row, "  \n  ", whitespace)
        self.write_note_pdf(row, "Konsulttjänst", with_note)

        for path in (empty, whitespace):
            text = self.pdf_text(path)
            self.assertNotIn("Avser:", text)
            self.assertNotIn("Överenskommen kostnad enligt fakturan.", text)
        self.assertIn("Avser:", self.pdf_text(with_note))
        self.assertIn("Konsulttjänst", self.pdf_text(with_note))
        self.assertLess(self.specification_y(empty), self.specification_y(with_note))

    INVOICE_TEXT = (
        "Betalning sker till Exempelbolaget AB. Swish 123 000 00 00. "
        "Ange fakturanummret vid betalning Varan förblir vår egendom tills full betalning erlagts. "
        "Ev. anmärkningar på fakturan ska göras inom 5 dgr."
        "Avgift per påminnelse: 150:-. Försenad betalning debiteras 23% ränta."
    )

    def test_reminder_pdf_leaves_out_fee_and_interest_clauses_from_the_invoice_text(self):
        """The invoice text is kept, but a reminder never repeats its old terms."""
        row, _ = self.save_p1()
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET note=? WHERE id=?", (self.INVOICE_TEXT, row["id"]))
            row = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.app.set_setting('sender_name','Exempelbolaget AB')
        self.app.set_setting('payment_details','Swish: 123 000 00 00')
        path = self.workspace / "invoice-text-reminder.pdf"
        self.app.ReminderApp.write_pdf(
            self.owner, path, dict(row), "P1", 60.0, self.original_date, 1000.0, 1060.0, "", "",
        )
        text = self.pdf_text(path)
        # Payment data belongs to the separate payment section, not Avser.
        self.assertIn("Exempelbolaget AB", text)
        self.assertIn("Swish: 123 000 00 00", text)
        self.assertNotIn("fakturanummret", text)
        self.assertNotIn("Avser:", text)
        self.assertIn("egendom tills full betalning", text)
        self.assertIn("anmärkningar på fakturan", text)
        # Old invoice clauses are stripped; the new rate is printed separately.
        self.assertNotIn("150", text)
        self.assertNotIn("Avgift per påminnelse", text)
        self.assertNotIn("23%", text)
        self.assertEqual(text.count("23 %"), 1)
        self.assertIn("Dröjsmålsränta:", text)
        # The lawful fee is stated once, by the reminder itself.
        self.assertIn("60", text)
        self.assertIn("4 §", text)

    def test_a_note_with_only_old_terms_leaves_no_empty_avser_row(self):
        row, _ = self.save_p1()
        with self.app.connect() as db:
            db.execute(
                "UPDATE invoices SET note=? WHERE id=?",
                ("Avgift per påminnelse: 150:-. Försenad betalning debiteras 23% ränta.", row["id"]),
            )
            row = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        path = self.workspace / "only-terms-note.pdf"
        self.app.ReminderApp.write_pdf(
            self.owner, path, dict(row), "P1", 60.0, self.original_date, 1000.0, 1060.0, "", "",
        )
        text = self.pdf_text(path)
        self.assertNotIn("Avser:", text)
        self.assertNotIn("150", text)
        self.assertIn("Dröjsmålsränta: 23 %", text)

    def test_the_stored_invoice_text_itself_is_never_rewritten(self):
        """Only reminders are cleaned; the invoice keeps its own wording."""
        row, _ = self.save_p1()
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET note=? WHERE id=?", (self.INVOICE_TEXT, row["id"]))
        path = self.workspace / "keep-note.pdf"
        self.app.ReminderApp.write_pdf(
            self.owner, path, dict(row), "P1", 60.0, self.original_date, 1000.0, 1060.0, "", "",
        )
        with self.app.connect() as db:
            stored = db.execute("SELECT note FROM invoices WHERE id=?", (row["id"],)).fetchone()["note"]
        self.assertEqual(stored, self.INVOICE_TEXT)

    def test_reminder_note_helper_keeps_payment_terms_and_drops_rates(self):
        kept = self.app.reminder_note_text(self.INVOICE_TEXT)
        self.assertTrue(kept.startswith("Betalning sker till Exempelbolaget AB."))
        self.assertIn("Ev. anmärkningar på fakturan ska göras inom 5 dgr.", kept)
        self.assertNotIn("150", kept)
        self.assertNotIn("ränta", kept.casefold())
        self.assertEqual(
            self.app.reminder_note_omitted(self.INVOICE_TEXT),
            ("Avgift per påminnelse: 150:-.", "Försenad betalning debiteras 23% ränta."),
        )
        english = "Payment to Exempelbolaget AB. Reminder fee: SEK 150. Late payment is subject to 23% interest. Objections within 5 days."
        self.assertEqual(self.app.reminder_note_text(english), "Payment to Exempelbolaget AB. Objections within 5 days.")
        # A note without any term clause is returned unchanged.
        self.assertEqual(self.app.reminder_note_text("Konsulttjänst 2026."), "Konsulttjänst 2026.")
        self.assertEqual(self.app.reminder_note_text(""), "")
        # A product wording is not an interest clause and stays.
        self.assertEqual(
            self.app.reminder_note_text("Räntefri delbetalning 12 månader. Betalning till Exempelbolaget AB."),
            "Räntefri delbetalning 12 månader. Betalning till Exempelbolaget AB.",
        )
        self.assertEqual(self.app.reminder_note_text("Dröjsmålsränta 23 % debiteras."), "")

    def test_new_reminder_prints_contractual_rate_but_no_accrued_interest(self):
        row, _ = self.save_p1()
        for level in ("P1", "P2"):
            for language in ("sv", "en"):
                with self.subTest(level=level, language=language):
                    self.app.set_language(language)
                    path = self.workspace / f"interest-{level}-{language}.pdf"
                    self.app.ReminderApp.write_pdf(
                        self.owner, path, dict(row), level, 60.0, self.original_date,
                        1000.0, 1060.0, "", "",
                    )
                    text = self.pdf_text(path)
                    self.assertEqual(text.count("23 %"), 1)
                    if language == "sv":
                        self.assertIn("per år", text)
                        self.assertNotIn("endast om det avtalats", text)
                        self.assertIn("Ingen upplupen ränta", text)
                        self.assertIn("1 060,00 kr", text)
                    else:
                        self.assertIn("per annum", text)
                        self.assertNotIn("only if agreed", text)
                        self.assertIn("No accrued interest", text)
        self.app.set_language("sv")

    def test_historical_snapshot_without_rate_never_gains_interest_when_reprinted(self):
        row, _ = self.save_p1()
        terms = self.app.current_reminder_terms(60.0)
        terms.pop("interest_rate")
        path = self.workspace / "historical-no-interest.pdf"
        self.app.ReminderApp.write_pdf(
            self.owner, path, dict(row), "P1", 60.0, self.original_date,
            1000.0, 1060.0, "", "", terms,
        )
        text = self.pdf_text(path).casefold()
        self.assertNotIn("23 %", text)
        self.assertNotIn("ränta", text)

    def test_per_reminder_pdf_footer_never_says_once_per_claim(self):
        row, _ = self.save_p1()
        self.app.set_setting("fee_model", "per_reminder")
        for language in ("sv", "en"):
            for level in ("P1", "P2"):
                with self.subTest(language=language, level=level):
                    self.app.set_language(language)
                    path = self.workspace / f"per-reminder-{language}-{level}.pdf"
                    self.app.ReminderApp.write_pdf(self.owner, path, dict(row), level, 150.0,
                                                   self.original_date, 1000.0, 1150.0, "", "")
                    text = self.pdf_text(path)
                    self.assertNotIn("en gång per fordran", text)
                    self.assertNotIn("once per claim", text)
                    self.assertIn("Avgift per påminnelse" if language == "sv" else "Fee per reminder", text)
                    self.assertIn("150,00" if language == "sv" else "150.00", text)
                    expected = 1300.0 if level == "P2" else 1150.0
                    self.assertIn(self.app.money(expected, "SEK"), text)
        self.app.set_language("sv")

    def test_avser_uses_two_original_description_lines_not_saved_footer_noise(self):
        row, _ = self.save_p1()
        original = self.workspace / "original-subject.pdf"
        def original_pdf(description):
            with fitz.open() as document:
                page = document.new_page()
                page.insert_text((50, 50), f"Fakturanummer: {row['invoice_no']}\nBeskrivning\n" + description)
                document.save(original)
        original_pdf("Avbetalning 3 pa Hummer H2 Limousine\nmed reg. ABC123 enligt avtal.\nTredje raden ska inte kopieras\nEO Enligt Ovan Tot\nBetalning sker till Exempelbolaget AB. Swish 123")
        values = dict(row)
        values.update(source=str(original), source_hash="", note="Wrong saved text EO Enligt Ovan Tot Betalning sker till Exempelbolaget AB.")
        snapshot = self.app.capture_reminder_snapshot(values, 60.0, self.original_date.isoformat(), "P1")
        saved = self.app.read_reminder_snapshot(snapshot)
        subject = "Avbetalning 3 pa Hummer H2 Limousine med reg. ABC123 enligt avtal."
        self.assertEqual(saved["row"]["reminder_subject"], subject)
        # Once captured, the reminder uses its own original subject, even if the
        # source file is replaced later. The invoice's saved note is untouched.
        original.unlink()
        original_pdf("Changed original description")
        path = self.workspace / "original-subject-reminder.pdf"
        self.app.ReminderApp.write_pdf(self.owner, path, saved["row"], "P1", 60.0,
                                      self.original_date, 1000.0, 1060.0, "", "", saved["terms"])
        text = " ".join(self.pdf_text(path).split())
        self.assertIn(subject, text)
        for unwanted in ("Wrong saved text", "EO Enligt Ovan", "Tredje raden", "Changed original"):
            self.assertNotIn(unwanted, text)
        self.assertEqual(values["note"], "Wrong saved text EO Enligt Ovan Tot Betalning sker till Exempelbolaget AB.")

    def test_write_letter_passes_snapshot_terms_to_pdf_writer(self):
        row, original_path = self.save_p1()
        terms = {"fee": 150.0, "objection_days": "7", "payment_deadline_days": "9"}
        fake = SimpleNamespace(write_pdf=Mock(side_effect=lambda path, *args: Path(path).write_bytes(b"replacement PDF")))
        with patch.object(self.app, "open_path"):
            result = self.app.ReminderApp.write_letter(
                fake, row, "P1", 150.0, "", reminder_date=self.original_date,
                output_path=original_path, reminder_terms=terms,
            )
        self.assertEqual(result, original_path)
        self.assertEqual(fake.write_pdf.call_args.args[-1], terms)

    def test_invoice_without_p1_is_not_regenerated(self):
        row, _ = self.save_p1()
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET p1_date='' WHERE id=?", (row["id"],))
            row = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.owner.write_letter = Mock()
        self.assertIsNone(self.app.ReminderApp.update_p1_logo(self.owner, row, "new.svg"))
        self.owner.write_letter.assert_not_called()

    def test_atomic_p1_replacement_uses_original_date_and_filename(self):
        row, original_path = self.save_p1()
        written = []

        def write_pdf(path, *args):
            written.append((path, args[3]))
            Path(path).write_bytes(b"replacement P1")

        fake = SimpleNamespace(write_pdf=write_pdf)
        with patch.object(self.app, "open_path", return_value=True):
            result = self.app.ReminderApp.write_letter(
                fake, row, "P1", 150.0, "old.svg",
                reminder_date=self.original_date, output_path=original_path,
            )
        self.assertEqual(result, original_path)
        self.assertEqual(original_path.read_bytes(), b"replacement P1")
        self.assertEqual(written[0][1], self.original_date)
        self.assertNotEqual(written[0][0], original_path)
        self.assertFalse(written[0][0].exists())

    def test_failed_pdf_write_preserves_original_file_and_removes_temporary_file(self):
        row, original_path = self.save_p1()
        fake = SimpleNamespace(write_pdf=Mock(side_effect=RuntimeError("synthetic PDF failure")))
        with patch.object(self.app.messagebox, "showerror", create=True) as error:
            result = self.app.ReminderApp.write_letter(
                fake, row, "P1", 150.0, "old.svg",
                reminder_date=self.original_date, output_path=original_path,
            )
        self.assertIsNone(result)
        self.assertEqual(original_path.read_bytes(), b"original P1")
        self.assertEqual(list(self.app.EXPORT_DIR.glob(".paypamin-reminder-*.pdf")), [])
        error.assert_called_once()


if __name__ == "__main__":
    unittest.main()
