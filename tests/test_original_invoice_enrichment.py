import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_database import load_headless_app


HISTORY_FIELDS = (
    "invoice_no", "amount", "currency", "paid", "p1_date", "p2_date", "sent_count",
    "p1_snapshot", "p2_snapshot", "p1_draft_date", "p2_draft_date",
    "p1_sent_date", "p2_sent_date", "ledger_first_seen", "ledger_last_seen", "created",
)


class OriginalInvoiceEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temporary.name)
        self.app = load_headless_app(self.workspace)
        self.app.DB_PATH = self.workspace / "original-enrichment.sqlite3"
        self.app.init_db()
        from invoice_attachments import AttachmentImport
        self.attachment_review=patch.object(self.app,'review_original_attachments',side_effect=lambda owner,path,*args,**kwargs:AttachmentImport(Path(path),Path(path),''))
        self.attachment_review_mock=self.attachment_review.start()
        self.addCleanup(self.attachment_review.stop)
        self.original = self.workspace / "original.pdf"
        self.original.write_bytes(b"original invoice PDF")

        def cleanup():
            for handler in self.app.logger.handlers[:]:
                self.app.logger.removeHandler(handler)
                handler.close()
            self.temporary.cleanup()

        self.addCleanup(cleanup)

    def save_ledger_invoice(self):
        values = {
            "customer": "Reskontrakund AB", "invoice_no": "1001",
            "invoice_date": "2026-10-01", "due_date": "2026-10-31",
            "template_vendor": "", "amount": 2000.0, "currency": "SEK", "paid": 500.0,
            "email": "kund@example.test", "source": "", "source_hash": "",
            "note": "B 671", "reviewed": 1, "logo_file": None,
        }
        self.assertIsNone(self.app.save_invoice_record(values))
        with self.app.connect() as db:
            db.execute(
                """UPDATE invoices SET ledger_first_seen='2026-11-01',ledger_last_seen='2026-11-02',
                p1_date='2026-11-03',p2_date='2026-11-08',sent_count=2,
                p1_snapshot='p1-history',p2_snapshot='p2-history',
                p1_draft_date='2026-11-03 10:00:00',p2_draft_date='2026-11-08 10:00:00',
                p1_sent_date='2026-11-03 11:00:00',p2_sent_date='2026-11-08 11:00:00'
                WHERE invoice_no='1001'"""
            )
            return db.execute("SELECT * FROM invoices WHERE invoice_no='1001'").fetchone()

    def history(self, row):
        return {field: row[field] for field in HISTORY_FIELDS}

    def candidate(self, invoice_no="1001", candidate_hash="a" * 64):
        section = SimpleNamespace(text=f"Faktura {invoice_no}\nAvser Konsulttjänst", page_indexes=[0])
        values = {
            "invoice_no": invoice_no, "customer": "Kund AB med fullständigt namn",
            "invoice_date": "2026-10-01", "due_date": "2026-11-15",
            "amount": 9999.0, "currency": "EUR", "paid": 0.0,
            "email": "faktura@example.test", "note": "Konsulttjänst september",
        }
        return section, values, candidate_hash

    def owner(self, row, invoice_dialog):
        return SimpleNamespace(
            selected=lambda: row,
            guess_supplier=Mock(return_value="Leverantör AB"),
            apply_saved_zones=Mock(side_effect=lambda path, vendor, values, page_indexes: values),
            preview_invoice=Mock(side_effect=lambda path, values, vendor, page_indexes: values),
            invoice_dialog=invoice_dialog,
        )

    def import_pdf(self, owner, candidates):
        with patch.object(self.app.filedialog, "askopenfilename", create=True, return_value=str(self.original)), patch.object(
            self.app, "read_invoice_candidates", return_value=candidates
        ), patch.object(self.app.messagebox, "showinfo", create=True):
            return self.app.ReminderApp.import_original_invoice(owner)

    def test_original_pdf_enriches_same_ledger_row_and_preserves_all_history(self):
        row = self.save_ledger_invoice()
        before = self.history(row)

        def save_reviewed(title, **kwargs):
            self.assertEqual(title, "Komplettera faktura från original-PDF")
            self.assertTrue(kwargs["enrich_original"])
            merged = self.app.merge_original_invoice_values(kwargs["row"], kwargs["guess"])
            merged.update(
                source=kwargs["source"], source_hash=kwargs["source_hash"], reviewed=1,
            )
            self.assertIsNone(self.app.save_invoice_record(merged, kwargs["row"]["id"]))
            return True

        dialog = Mock(side_effect=save_reviewed)
        owner = self.owner(row, dialog)
        result = self.import_pdf(owner, [self.candidate()])

        self.assertIsNotNone(result)
        self.assertEqual(result["id"], row["id"])
        self.assertEqual(result["source"], str(self.original.resolve()))
        self.assertEqual(result["source_hash"], "a" * 64)
        self.assertEqual(result["customer"], "Kund AB med fullständigt namn")
        self.assertEqual(result["due_date"], "2026-11-15")
        self.assertEqual(result["email"], "faktura@example.test")
        self.assertEqual(result["note"], "Konsulttjänst september")
        self.assertEqual(result["template_vendor"], "Leverantör AB")
        self.assertEqual(self.history(result), before)
        with self.app.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM invoices").fetchone()[0], 1)
        self.assertEqual(dialog.call_args.kwargs["source_hash"], "a" * 64)
        owner.preview_invoice.assert_called_once()

        later_entry = SimpleNamespace(
            customer=result["customer"], invoice_no="1001", invoice_date=result["invoice_date"],
            due_date=result["due_date"], amount=2000.0, currency="SEK", balance=1500.0,
            paid=500.0, note="B 671",
        )
        later_report = SimpleNamespace(
            list_date="2026-11-03", entries=(later_entry,), total_verified=True,
        )
        self.app.apply_ledger_import(self.app.DB_PATH, later_report)
        with self.app.connect() as db:
            after_ledger = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.assertEqual(after_ledger["source"], str(self.original.resolve()))
        self.assertEqual(after_ledger["source_hash"], "a" * 64)
        self.assertEqual(after_ledger["note"], "Konsulttjänst september")
        self.assertEqual(after_ledger["paid"], 500.0)
        self.assertEqual(after_ledger["p1_snapshot"], "p1-history")
        self.assertEqual(after_ledger["p2_snapshot"], "p2-history")
        self.assertEqual(after_ledger["ledger_last_seen"], "2026-11-03")

    def test_copy_request_excludes_available_originals_and_other_rows(self):
        row=self.save_ledger_invoice()
        self.assertEqual([r['id'] for r in self.app.ledger_invoice_copies_needed(['1001'])],[row['id']])
        self.assertEqual(self.app.ledger_invoice_copies_needed(['9999']),[])
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET source=? WHERE id=?",(str(self.original),row['id']))
        self.assertEqual(self.app.ledger_invoice_copies_needed(),[])
        self.original.unlink()
        self.assertEqual(len(self.app.ledger_invoice_copies_needed()),1)
        with self.app.connect() as db:db.execute("UPDATE invoices SET ignored=1 WHERE id=?",(row['id'],))
        self.assertEqual(self.app.ledger_invoice_copies_needed(),[])

    def test_batch_copy_request_links_paid_invoice_without_changing_history(self):
        row=self.save_ledger_invoice()
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET paid=amount WHERE id=?",(row['id'],))
            row=db.execute("SELECT * FROM invoices WHERE id=?",(row['id'],)).fetchone()
        before=self.history(row)
        def save_reviewed(title,**kwargs):
            merged=self.app.merge_original_invoice_values(kwargs['row'],kwargs['guess'])
            merged.update(source=kwargs['source'],source_hash=kwargs['source_hash'],reviewed=1)
            self.assertIsNone(self.app.save_invoice_record(merged,kwargs['row']['id']))
            return True
        owner=self.owner(row,Mock(side_effect=save_reviewed));owner.refresh=Mock()
        with patch.object(self.app.filedialog,'askopenfilenames',create=True,return_value=(str(self.original),str(self.original))), patch.object(self.app,'read_invoice_candidates',return_value=[self.candidate()]) as read, patch.object(self.app.messagebox,'showinfo',create=True):
            result=self.app.ReminderApp.import_ledger_copies(owner)
        self.assertEqual(result,dict(linked=1,remaining=0,unmatched=0,failed=0))
        read.assert_called_once()
        with self.app.connect() as db:
            rows=db.execute("SELECT * FROM invoices").fetchall()
        self.assertEqual(len(rows),1)
        self.assertEqual(self.history(rows[0]),before)
        self.assertEqual(self.app.ledger_invoice_copies_needed(),[])

    def test_cancel_copy_picker_does_not_change_ledger(self):
        row=self.save_ledger_invoice()
        owner=self.owner(row,Mock());owner.refresh=Mock()
        with patch.object(self.app.filedialog,'askopenfilenames',create=True,return_value=()), patch.object(self.app,'read_invoice_candidates') as read:
            self.assertIsNone(self.app.ReminderApp.import_ledger_copies(owner))
        read.assert_not_called();owner.invoice_dialog.assert_not_called()
        self.assertEqual(len(self.app.ledger_invoice_copies_needed()),1)

    def test_unknown_numbers_and_read_errors_never_create_invoices(self):
        row=self.save_ledger_invoice()
        owner=self.owner(row,Mock());owner.refresh=Mock()
        with patch.object(self.app.filedialog,'askopenfilenames',create=True,return_value=('unknown.pdf','broken.pdf')), patch.object(self.app,'read_invoice_candidates',side_effect=[[self.candidate('9999')],ValueError('unreadable')]), patch.object(self.app.messagebox,'showinfo',create=True), self.assertLogs(self.app.logger,level='ERROR'):
            result=self.app.ReminderApp.import_ledger_copies(owner)
        self.assertEqual(result,dict(linked=0,remaining=1,unmatched=1,failed=1))
        owner.invoice_dialog.assert_not_called()
        with self.app.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM invoices').fetchone()[0],1)

    def test_copy_request_restricts_to_receipt_ids(self):
        row=self.save_ledger_invoice()
        owner=self.owner(row,Mock());owner.refresh=Mock()
        with patch.object(self.app.filedialog,'askopenfilenames',create=True) as pick, patch.object(self.app.messagebox,'showinfo',create=True):
            result=self.app.ReminderApp.import_ledger_copies(owner,invoice_ids=[])
        pick.assert_not_called()
        self.assertEqual(result['remaining'],0)
        self.assertEqual(len(self.app.ledger_invoice_copies_needed()),1)

    def attachment_pdf(self):
        import fitz
        self.original.unlink()
        with fitz.open() as pdf:
            pdf.new_page().insert_text((60,80),'Fakturanummer 1001\nKund: Example Customer AB\nFakturadatum 2026-10-01\nForfallodatum 2026-10-31\nAtt betala 2000,00 SEK')
            pdf.new_page().insert_text((60,80),'Attachment terms\nInvoice 9999\nAmount due 99999 SEK')
            pdf.save(self.original)

    def test_cleaned_original_is_linked_only_after_review_and_financial_history_is_unchanged(self):
        import fitz
        from invoice_attachments import AttachmentStore,file_digest,page_signature,prepare_copy
        row=self.save_ledger_invoice();before=self.history(row)
        self.attachment_pdf();original_bytes=self.original.read_bytes()
        store=AttachmentStore(self.app.connect)
        with fitz.open(self.original) as doc:signatures=tuple(page_signature(p) for p in doc)
        def select_pages(owner,path,*args,**kwargs):
            return prepare_copy(path,self.workspace/'copies',signatures,{1},file_digest(path),store=store,remember=True)
        self.attachment_review_mock.side_effect=select_pages
        def save_reviewed(title,**kwargs):
            source=Path(kwargs['source'])
            self.assertNotEqual(source,self.original)
            with fitz.open(source) as doc:
                self.assertEqual(len(doc),1);self.assertNotIn('9999',doc[0].get_text())
            self.assertEqual(store.suggestions(signatures),set())
            merged=self.app.merge_original_invoice_values(kwargs['row'],kwargs['guess'])
            merged.update(source=str(source),source_hash=kwargs['source_hash'],reviewed=1)
            self.assertIsNone(self.app.save_invoice_record(merged,row['id']))
            return True
        owner=self.owner(row,Mock(side_effect=save_reviewed))
        with patch.object(self.app.messagebox,'showinfo',create=True):
            result=self.app.ReminderApp.import_original_invoice(owner,row=row,path=str(self.original))
        self.assertIsNotNone(result)
        self.assertEqual(self.history(result),before)
        self.assertEqual(self.original.read_bytes(),original_bytes)
        self.assertTrue(Path(result['source']).is_file())
        self.assertEqual(store.suggestions(signatures),{1})

    def test_cancel_final_invoice_save_discards_copy_and_does_not_learn(self):
        import fitz
        from invoice_attachments import AttachmentStore,file_digest,page_signature,prepare_copy
        row=self.save_ledger_invoice();self.attachment_pdf()
        store=AttachmentStore(self.app.connect)
        with fitz.open(self.original) as doc:signatures=tuple(page_signature(p) for p in doc)
        self.attachment_review_mock.side_effect=lambda owner,path,*args,**kwargs:prepare_copy(path,self.workspace/'copies',signatures,{1},file_digest(path),store=store,remember=True)
        owner=self.owner(row,Mock(return_value=False))
        result=self.app.ReminderApp.import_original_invoice(owner,row=row,path=str(self.original))
        self.assertIsNone(result)
        self.assertEqual(list((self.workspace/'copies').glob('*.pdf')),[])
        self.assertEqual(store.suggestions(signatures),set())
        self.assertTrue(self.original.is_file())

    def test_cancel_attachment_review_never_reads_or_links_an_original(self):
        row=self.save_ledger_invoice()
        self.attachment_review_mock.return_value=None;self.attachment_review_mock.side_effect=None
        owner=self.owner(row,Mock())
        with patch.object(self.app,'read_invoice_candidates') as read:
            self.assertIsNone(self.app.ReminderApp.import_original_invoice(owner,row=row,path=str(self.original)))
        read.assert_not_called();owner.invoice_dialog.assert_not_called()

    def test_known_different_invoice_number_is_blocked_before_preview(self):
        row = self.save_ledger_invoice()
        before = self.history(row)
        dialog = Mock(return_value=True)
        owner = self.owner(row, dialog)
        with patch.object(self.app.messagebox, "showerror", create=True) as error:
            result = self.import_pdf(owner, [self.candidate("2002")])
        self.assertIsNone(result)
        owner.preview_invoice.assert_not_called()
        dialog.assert_not_called()
        error.assert_called_once()
        with self.app.connect() as db:
            saved = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
        self.assertEqual(self.history(saved), before)
        self.assertEqual(saved["source"], "")

    def test_unreadable_number_is_verified_again_after_preview(self):
        row = self.save_ledger_invoice()
        dialog = Mock(return_value=True)
        owner = self.owner(row, dialog)
        owner.preview_invoice.side_effect = lambda path, values, vendor, page_indexes: {
            **values, "invoice_no": "9999",
        }
        with patch.object(self.app.messagebox, "showerror", create=True) as error:
            result = self.import_pdf(owner, [self.candidate("")])
        self.assertIsNone(result)
        owner.preview_invoice.assert_called_once()
        dialog.assert_not_called()
        error.assert_called_once()
        with self.app.connect() as db:
            source = db.execute("SELECT source FROM invoices WHERE id=?", (row["id"],)).fetchone()[0]
        self.assertEqual(source, "")

    def test_cancelled_review_does_not_change_ledger_row(self):
        row = self.save_ledger_invoice()
        before = dict(row)
        dialog = Mock(return_value=False)
        owner = self.owner(row, dialog)
        result = self.import_pdf(owner, [self.candidate()])
        self.assertIsNone(result)
        dialog.assert_called_once()
        with self.app.connect() as db:
            saved = dict(db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone())
        self.assertEqual(saved, before)

    def test_empty_pdf_fields_do_not_erase_existing_information(self):
        row = self.save_ledger_invoice()
        merged = self.app.merge_original_invoice_values(row, {
            "invoice_no": "9999", "amount": 1.0, "currency": "EUR", "paid": 0.0,
            "customer": "", "invoice_date": "", "due_date": "", "email": "", "note": "",
            "template_vendor": "", "logo_file": "supplier.svg",
        })
        self.assertEqual(merged["customer"], row["customer"])
        self.assertEqual(merged["note"], row["note"])
        self.assertEqual(merged["due_date"], row["due_date"])
        self.assertEqual(merged["logo_file"], "supplier.svg")
        self.assertEqual(self.history(merged), self.history(row))

    def test_import_folder_pdf_corrects_wrong_ledger_customer_and_adds_terms_and_invoice_text(self):
        import fitz
        from ledger_import import apply_ledger_import, parse_ledger_pages

        ledger = parse_ledger_pages([
            "Exempelbolaget AB\nKundreskontralista\nPer datum 2026-11-27\n"
            "105 Andreas Andersson\n"
            "6480 2026-11-10 2026-11-20 B 671 SEK 2 439,00 2 439,00\n"
            "Antal fakturor 1\nTotalsumma i SEK 2 439,00\n1/1\n"
        ])
        apply_ledger_import(self.app.DB_PATH, ledger)

        import_dir = self.workspace / "import"
        import_dir.mkdir(exist_ok=True)
        self.app.IMPORT_DIR = import_dir
        pdf_path = import_dir / "faktura_6480.pdf"
        doc = fitz.open()
        try:
            page = doc.new_page(width=595, height=842)
            page.insert_text((40, 60), "Exempelbolaget AB")
            page.insert_text((40, 90), "Fakturanummer: 6480")
            page.insert_text((40, 110), "Fakturadatum: 2026-11-10")
            page.insert_text((40, 130), "Förfallodatum: 2026-11-20")
            page.insert_text((40, 150), "Betalningsvillkor: 10 dagar netto")
            page.insert_text((320, 110), "Fakturaadress:")
            page.insert_text((320, 130), "Svenssons Åkeri AB")
            page.insert_text((320, 148), "Industrivägen 9")
            page.insert_text((320, 166), "702 10 Örebro")
            page.insert_text((40, 240), "Benämning")
            page.insert_text((40, 258), "Moms")
            page.insert_text((40, 276), "Totalt")
            page.insert_text((40, 296), "Byte av vindruta reg.nr ABC 123")
            page.insert_text((40, 420), "Att betala 2 439,00 SEK")
            pdf_path.write_bytes(doc.tobytes())
        finally:
            doc.close()

        fake = SimpleNamespace(
            _import_scan_running=False,
            refresh=Mock(),
            guess_supplier=Mock(return_value="Exempelbolaget AB"),
            apply_saved_zones=Mock(side_effect=lambda _p, _v, g, page_indexes=None: g),
        )
        with patch.object(self.app, "show_due_reminder_dialog"):
            self.app.ReminderApp.scan_import_folder(fake, automatic=True, paths=[pdf_path])

        with self.app.connect() as db:
            updated = db.execute("SELECT * FROM invoices WHERE invoice_no='6480'").fetchone()
        self.assertEqual(updated["customer"], "Svenssons Åkeri AB")
        self.assertEqual(updated["customer_type"], "business")
        self.assertEqual(updated["payment_terms"], "10 dagar netto")
        self.assertEqual(updated["note"], "Byte av vindruta reg.nr ABC 123")
        self.assertEqual(updated["amount"], 2439.0)

    def test_add_invoice_pdf_button_enriches_ledger_row_instead_of_duplicate_warning(self):
        from ledger_import import apply_ledger_import, parse_ledger_pages

        ledger = parse_ledger_pages([
            "Exempelbolaget AB\nKundreskontralista\nPer datum 2026-11-27\n"
            "105 Andreas Andersson\n"
            "6479 2026-11-12 2026-11-22 B 672 SEK 15 875,00 15 875,00\n"
            "Antal fakturor 1\nTotalsumma i SEK 15 875,00\n1/1\n"
        ])
        apply_ledger_import(self.app.DB_PATH, ledger)

        def save_dialog(title, **kwargs):
            self.assertEqual(title, "Komplettera faktura från original-PDF")
            self.assertTrue(kwargs["enrich_original"])
            merged = self.app.merge_original_invoice_values(kwargs["row"], kwargs["guess"])
            merged.update(source=kwargs["source"], source_hash=kwargs["source_hash"], reviewed=1)
            self.assertIsNone(self.app.save_invoice_record(merged, kwargs["row"]["id"]))
            return True

        fake = SimpleNamespace(
            guess_supplier=Mock(return_value="Exempelbolaget AB"),
            apply_saved_zones=Mock(side_effect=lambda _p, _v, g, page_indexes=None: g),
            preview_invoice=Mock(side_effect=lambda _p, g, _v, page_indexes=None: g),
            invoice_dialog=Mock(side_effect=save_dialog),
            refresh=Mock(),
        )
        candidate = (
            SimpleNamespace(text="Faktura 6479", page_indexes=(0,)),
            {
                "invoice_no": "6479",
                "customer": "Kista Transport AB",
                "invoice_date": "2026-11-12",
                "due_date": "2026-11-22",
                "payment_terms": "10 dagar netto",
                "amount": 15875.0,
                "currency": "SEK",
                "note": "Specialglas limousin",
            },
            "hash-6479",
        )
        with (
            patch.object(self.app.filedialog, "askopenfilename", create=True, return_value=str(self.original)),
            patch.object(self.app, "read_invoice_candidates", return_value=[candidate]),
            patch.object(self.app.messagebox, "showwarning", create=True) as dup_warn,
        ):
            self.app.ReminderApp.import_invoice(fake)
        dup_warn.assert_not_called()
        with self.app.connect() as db:
            saved = db.execute("SELECT * FROM invoices WHERE invoice_no='6479'").fetchone()
        self.assertEqual(saved["customer"], "Kista Transport AB")
        self.assertEqual(saved["payment_terms"], "10 dagar netto")
        self.assertEqual(saved["note"], "Specialglas limousin")

    def test_import_scan_replaces_ledger_row_even_when_source_hash_already_matched_earlier_version(self):
        from invoice_parser import InvoiceSection
        from ledger_import import apply_ledger_import, parse_ledger_pages

        import_dir = self.workspace / "import"
        import_dir.mkdir(parents=True, exist_ok=True)
        self.app.IMPORT_DIR = import_dir

        pdf = import_dir / "faktura_6479.pdf"
        pdf.write_bytes(b"limoeurope-6479-bytes")
        existing_hash = self.app.file_sha256(pdf)

        ledger = parse_ledger_pages([
            "LimoEurope\nKundreskontralista\nPer datum 2026-11-26\n"
            "105 Andreas Andersson\n"
            "6479 2026-11-12 2026-11-22 SEK 15 875,00 15 875,00\n"
            "Antal fakturor 1\nTotalsumma i SEK 15 875,00\n1/1\n"
        ])
        apply_ledger_import(self.app.DB_PATH, ledger)
        # Simulate v0.7.3 state: source + source_hash already linked, but payment_terms/note missing!
        with self.app.connect() as db:
            db.execute(
                "UPDATE invoices SET source=?, source_hash=?, note='Lev ant' WHERE invoice_no='6479'",
                (str(pdf.resolve()), existing_hash),
            )

        pdf_text = (
            "LimoEurope\n"
            "FAKTURA\n"
            "Fakturanummer: 6479\n"
            "Fakturadatum: 2026-11-12\n"
            "Förfallodatum: 2026-11-22\n"
            "Betalningsvillkor: 10 dagar netto\n"
            "Kund:\n"
            "Andreas Andersson\n"
            "Sveavägen 10\n"
            "111 57 Stockholm\n"
            "Benämning\n"
            "Lev ant\n"
            "Enh\n"
            "À-pris\n"
            "Summa\n"
            "VIP-transport Arlanda\n"
            "Exkl. moms\n"
            "Moms\n"
            "Öresavrundning\n"
            "Att betala\n"
            "12 700,00\n"
            "3 175,00\n"
            "0,00\n"
            "15 875,00\n"
        )
        fake = SimpleNamespace(
            _import_scan_running=False,
            guess_supplier=Mock(return_value="LimoEurope"),
            apply_saved_zones=Mock(side_effect=lambda _p, _v, g, page_indexes=None: g),
            preview_invoice=Mock(side_effect=AssertionError("Must not open preview")),
            add_invoice=Mock(side_effect=AssertionError("Must not open add dialog")),
            refresh=Mock(),
        )
        with (
            patch.object(self.app, "extract_invoice_sections", return_value=[InvoiceSection((0,), pdf_text)]),
            patch.object(self.app.messagebox, "showinfo", create=True),
            patch.object(self.app, "show_due_reminder_dialog"),
        ):
            self.app.ReminderApp.scan_import_folder(fake, automatic=True)

        with self.app.connect() as db:
            updated = db.execute("SELECT * FROM invoices WHERE invoice_no='6479'").fetchone()
        self.assertEqual(updated["customer"], "Andreas Andersson")
        self.assertEqual(updated["payment_terms"], "10 dagar netto")
        self.assertEqual(updated["note"], "VIP-transport Arlanda")
        self.assertEqual(updated["amount"], 15875.0)
        self.assertEqual(updated["template_vendor"], "LimoEurope")
        # Verify P1 source check now finds ZERO differences!
        with patch.object(self.app, "extract_invoice_sections", return_value=[InvoiceSection((0,), pdf_text)]):
            self.assertEqual(self.app.verify_invoice_source(updated), [])

        # Second scan immediately afterwards must detect zero changes and do no redundant update.
        with (
            patch.object(self.app, "extract_invoice_sections", return_value=[InvoiceSection((0,), pdf_text)]),
            patch.object(self.app, "save_invoice_record", wraps=self.app.save_invoice_record) as save_spy,
            patch.object(self.app.messagebox, "showinfo", create=True),
            patch.object(self.app, "show_due_reminder_dialog"),
        ):
            self.app.ReminderApp.scan_import_folder(fake, automatic=True)
        save_spy.assert_not_called()

    def test_batch_pdf_with_25_invoices_replaces_existing_ledger_rows_and_splits_per_invoice(self):
        import fitz
        from import_watcher import ImportFolderMonitor
        from ledger_import import apply_ledger_import, parse_ledger_pages

        import_dir = self.workspace / "import_batch25"
        import_dir.mkdir(parents=True, exist_ok=True)
        self.app.IMPORT_DIR = import_dir

        # Step 1: Import 22 open invoices via Kundreskontralistan first (with generic/missing fields).
        ledger_lines = ["Exempelbolaget AB", "Kundreskontralista", "Per datum 2026-11-25"]
        total_sek = 0
        for idx in range(1, 23):
            inv_no = 7000 + idx
            amt = 1000 + idx * 100
            total_sek += amt
            ledger_lines.append(f"{100 + idx} Reskontra Kund {idx}")
            ledger_lines.append(f"{inv_no} 2026-11-01 2026-11-16 SEK {amt},00 {amt},00")
        ledger_lines.append("Antal fakturor 22")
        ledger_lines.append(f"Totalsumma i SEK {total_sek:,}".replace(",", " ") + ",00")
        ledger_lines.append("1/1")
        ledger = parse_ledger_pages(["\n".join(ledger_lines)])
        apply_ledger_import(self.app.DB_PATH, ledger)

        # Step 2: Drop a single batch PDF containing 25 invoices (the 22 ledger invoices + 3 brand-new ones) into import/.
        batch_pdf = import_dir / "faktura_bunt_25st.pdf"
        doc = fitz.open()
        for idx in range(1, 26):
            inv_no = 7000 + idx
            amt = 1000 + idx * 100
            page = doc.new_page(width=595, height=842)
            page_text = (
                f"Sida 1 av 1\n"
                f"Fakturanummer: {inv_no}\n"
                f"Fakturadatum: 2026-11-01\n"
                f"Förfallodatum: 2026-11-16\n"
                f"Betalningsvillkor: 15 dagar netto\n"
                f"Kund: Riktig Kund {idx} AB\n"
                f"Avser: Vindrutebyte order {idx}\n"
                f"ATT BETALA {amt},00 SEK\n"
            )
            page.insert_text((45, 60), page_text, fontname="helv", fontsize=10)
        doc.save(str(batch_pdf))
        doc.close()

        monitor = ImportFolderMonitor(import_dir)
        fake = SimpleNamespace(
            _import_scan_running=False,
            _import_monitor=monitor,
            guess_supplier=lambda *args, **kwargs: "Exempelbolaget AB",
            apply_saved_zones=lambda _p, _v, g, page_indexes=None: g,
            preview_invoice=lambda *args, **kwargs: self.fail("Batch of 25 must not open preview"),
            add_invoice=lambda **kwargs: self.fail("Batch of 25 must not open form"),
            refresh=lambda: None,
        )
        with (
            patch.object(self.app.messagebox, "showinfo", create=True),
            patch.object(self.app, "show_due_reminder_dialog"),
        ):
            self.app.ReminderApp.scan_import_folder(fake, automatic=True)

        # Batch container PDF is split into 25 per-invoice PDFs and removed.
        self.assertFalse(batch_pdf.exists())
        for idx in range(1, 26):
            inv_no = str(7000 + idx)
            split_file = import_dir / f"faktura_{inv_no}.pdf"
            self.assertTrue(split_file.is_file(), f"Missing split PDF for {inv_no}")

        with self.app.connect() as db:
            rows = {r["invoice_no"]: r for r in db.execute("SELECT * FROM invoices WHERE invoice_no >= '7001'").fetchall()}
        self.assertEqual(len(rows), 25)
        # Check that ALL 22 ledger-imported rows were replaced/enriched with the PDF's real data AND kept ledger markers!
        for idx in range(1, 23):
            inv_no = str(7000 + idx)
            row = rows[inv_no]
            self.assertEqual(row["customer"], f"Riktig Kund {idx} AB")
            self.assertEqual(row["customer_type"], "business")
            self.assertEqual(row["payment_terms"], "15 dagar netto")
            self.assertEqual(row["note"], f"Vindrutebyte order {idx}")
            self.assertEqual(row["template_vendor"], "Exempelbolaget AB")
            self.assertEqual(Path(row["source"]), (import_dir / f"faktura_{inv_no}.pdf").resolve())
            self.assertEqual(row["ledger_last_seen"], "2026-11-25")
            self.assertEqual(self.app.verify_invoice_source(row), [])

    def test_enrichment_rejects_mismatched_or_missing_number_and_invalid_amount(self):
        row=self.save_ledger_invoice()
        for number, amount in (('OTHER-1',100),('',100),('1001',float('nan')),
                               ('1001',float('inf')),('1001',-50)):
            with self.subTest(number=number,amount=amount):
                guess=dict(self.candidate()[1],invoice_no=number,amount=amount)
                with self.assertRaises(ValueError):
                    self.app.enrich_ledger_invoice_from_pdf(row,guess,str(self.original),'new-hash')
                with self.app.connect() as db:
                    self.assertEqual(dict(db.execute('SELECT * FROM invoices WHERE id=?',(row['id'],)).fetchone()),dict(row))

    def test_same_customer_keeps_invoice_email_and_explicit_logo_choice(self):
        row=self.save_ledger_invoice()
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET logo_file='' WHERE id=?",(row['id'],))
            row=db.execute('SELECT * FROM invoices WHERE id=?',(row['id'],)).fetchone()
        guess=dict(self.candidate()[1],customer=row['customer'],email='pdf@example.test',logo_file='pdf.svg')
        with patch.object(self.app,'export_reminder_journal'):
            self.assertTrue(self.app.enrich_ledger_invoice_from_pdf(row,guess,str(self.original),'changed-hash'))
        with self.app.connect() as db:
            saved=db.execute('SELECT * FROM invoices WHERE id=?',(row['id'],)).fetchone()
        self.assertEqual(saved['email'],row['email'])
        self.assertEqual(saved['logo_file'],'')
        self.assertEqual(self.history(saved),self.history(row))

    def test_customer_change_does_not_copy_old_customer_logo(self):
        row=self.save_ledger_invoice()
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET logo_file='old-customer.svg' WHERE id=?",(row['id'],))
            row=db.execute('SELECT * FROM invoices WHERE id=?',(row['id'],)).fetchone()
        with patch.object(self.app,'export_reminder_journal'):
            self.assertTrue(self.app.enrich_ledger_invoice_from_pdf(row,self.candidate()[1],str(self.original),'new-hash'))
        with self.app.connect() as db:
            saved=db.execute('SELECT * FROM invoices WHERE id=?',(row['id'],)).fetchone()
        self.assertNotEqual(saved['logo_file'],'old-customer.svg')
        self.assertEqual(self.history(saved),self.history(row))

    def test_number_match_wins_over_earlier_rows_hash_match(self):
        first=self.save_ledger_invoice()
        second=dict(first,invoice_no='1002',source_hash='hash-for-1002')
        self.assertIsNone(self.app.save_invoice_record(second))
        with self.app.connect() as db:
            db.execute("UPDATE invoices SET source_hash='shared-batch' WHERE id=?",(first['id'],))
        matched=self.app.find_duplicate_invoice('1002','shared-batch')
        self.assertEqual(matched['invoice_no'],'1002')

    def test_automatic_import_rejects_nonfinite_amounts(self):
        guess=dict(self.candidate()[1],invoice_no='NEW-1')
        for amount in (float('nan'),float('inf'),-10):
            with self.subTest(amount=amount):
                self.assertFalse(self.app.try_auto_save_imported_invoice(dict(guess,amount=amount),str(self.original),'unique'))
        with self.app.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM invoices').fetchone()[0],0)

    def test_scan_receipt_separates_new_and_updated_rows(self):
        row=self.save_ledger_invoice()
        owner=SimpleNamespace(_import_scan_running=False,refresh=Mock(),
                              guess_supplier=Mock(return_value=''),
                              apply_saved_zones=Mock(side_effect=lambda _p,_v,g,**kw:g))
        with patch.object(self.app,'read_invoice_candidates',return_value=[self.candidate()]), \
             patch.object(self.app,'show_due_reminder_dialog'), \
             patch.object(self.app,'export_reminder_journal'), \
             patch.object(self.app.messagebox,'showinfo',create=True) as info:
            self.app.ReminderApp.scan_import_folder(owner,paths=[self.original])
        text='\n'.join(call.args[1] for call in info.call_args_list)
        self.assertIn('Nya fakturor: 0',text)
        self.assertIn('Uppdaterade fakturor: 1',text)
        with self.app.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM invoices').fetchone()[0],1)


if __name__ == "__main__":
    unittest.main()
