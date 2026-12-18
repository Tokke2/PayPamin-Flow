"""Attachment cleaning is opt-in, page-content scoped, and non-destructive."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz

from invoice_attachments import AttachmentStore, file_digest, page_signature, prepare_copy


def document(path, pages):
    with fitz.open() as pdf:
        for text in pages:
            pdf.new_page().insert_text((60, 80), text)
        pdf.save(path)


class InvoiceAttachmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'invoice.pdf'
        document(self.source, ['Invoice 1001\nAmount due 2000 SEK', 'Attachment: terms and conditions'])
        self.before = self.source.read_bytes()
        self.digest = file_digest(self.source)
        with fitz.open(self.source) as pdf: self.signatures = tuple(page_signature(page) for page in pdf)
        self.db = self.root / 'company.sqlite'
        # Same closing behavior as app.connect(), including Windows handle safety.
        class Connection(sqlite3.Connection):
            def __exit__(self, *args):
                try: return super().__exit__(*args)
                finally: self.close()
        self.Connection = Connection
        self.connect = lambda: sqlite3.connect(self.db, factory=Connection)
        self.store = AttachmentStore(self.connect)

    def prepare(self, excluded=(1,), **kwargs):
        return prepare_copy(self.source, self.root / 'copies', self.signatures, excluded, self.digest, store=self.store, **kwargs)

    def test_copy_contains_only_kept_pages_original_is_unchanged_and_no_learning_before_accept(self):
        result = self.prepare(remember=True)
        self.addCleanup(result.discard)
        self.assertNotEqual(result.path, self.source)
        self.assertEqual(self.source.read_bytes(), self.before)
        with fitz.open(result.path) as pdf:
            self.assertEqual(len(pdf), 1)
            self.assertIn('Invoice 1001', pdf[0].get_text())
            self.assertNotIn('Attachment', pdf[0].get_text())
        self.assertEqual(self.store.suggestions(self.signatures), set())
        result.accept()
        self.assertEqual(AttachmentStore(self.connect).suggestions(self.signatures), {1})
        result.discard(); self.assertTrue(result.path.is_file())

    def test_cancel_after_page_selection_removes_only_the_disposable_copy(self):
        result = self.prepare(remember=True)
        result.discard()
        self.assertFalse(result.path.exists())
        self.assertEqual(self.source.read_bytes(), self.before)
        self.assertEqual(self.store.suggestions(self.signatures), set())

    def test_kept_suggestion_is_forgotten_only_after_successful_confirmed_import(self):
        self.store.remember(self.signatures, {1})
        result = self.prepare(excluded=(), remember=True)
        self.assertFalse(result.created)
        self.assertEqual(self.store.suggestions(self.signatures), {1})
        result.accept()
        self.assertEqual(self.store.suggestions(self.signatures), set())
        result.discard(); self.assertTrue(self.source.exists())

    def test_rules_follow_identical_content_not_page_position_or_filename(self):
        self.store.remember(self.signatures, {1})
        moved = self.root / 'another.pdf'
        document(moved, ['Attachment: terms and conditions', 'Different invoice 1002', 'Changed attachment terms'])
        with fitz.open(moved) as pdf: signatures = tuple(page_signature(page) for page in pdf)
        self.assertEqual(self.store.suggestions(signatures), {0})

    def test_visual_changes_and_company_database_changes_do_not_match(self):
        self.store.remember(self.signatures, {1})
        with fitz.open(self.source) as pdf:
            pdf[1].draw_rect(fitz.Rect(60, 120, 180, 180), fill=(1, 0, 0))
            self.assertNotEqual(page_signature(pdf[1]), self.signatures[1])
        other = AttachmentStore(lambda: sqlite3.connect(self.root / 'other.sqlite', factory=self.Connection))
        self.assertEqual(other.suggestions(self.signatures), set())

    def test_all_pages_invalid_indexes_and_changed_source_are_blocked(self):
        for excluded in ({0, 1}, {-1}, {2}, {True}):
            with self.subTest(excluded=excluded), self.assertRaises(ValueError): self.prepare(excluded)
        self.source.write_bytes(b'changed source')
        with self.assertRaises(ValueError): self.prepare()
        self.assertFalse((self.root / 'copies').exists())

    def test_learning_failure_does_not_remove_a_saved_linked_pdf(self):
        result = self.prepare(remember=True)
        with patch.object(self.store, 'remember', side_effect=sqlite3.OperationalError('locked')):
            with self.assertRaises(sqlite3.OperationalError): result.accept()
        result.discard(); self.assertTrue(result.path.is_file())

    def test_identical_page_both_kept_and_removed_is_not_learned_as_an_attachment(self):
        self.store.remember((self.signatures[1], self.signatures[1]), {0})
        self.assertEqual(self.store.suggestions(self.signatures), set())
