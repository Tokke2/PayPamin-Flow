"""Durable company-local JSON evidence without weakening financial commits."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from payment_register import PaymentRegister
from payment_matching import PaymentMatcher, invoice_state
from test_payment_matching import match_factory, add_invoice, bank_row, DIGEST


class PaymentRegisterTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.connect=match_factory(self.root/'company.sqlite')
        self.matcher=PaymentMatcher(self.connect);add_invoice(self.connect)
        self.path=self.root/'payment-register.json'
        self.register=PaymentRegister(self.connect,self.path)

    def test_whole_extraction_cache_is_atomic_on_duplicate_row_error(self):
        row=bank_row();self.register.save_rows(DIGEST,[row])
        other=bank_row('7000');other['record']=1
        with self.assertRaises(Exception):self.register.save_rows(DIGEST,[other,other])
        self.assertEqual(self.register.rows(DIGEST),[row])

    def test_drafts_complete_and_links_survive_restart_and_json_is_readable(self):
        row=bank_row(payer='Example payer')
        self.register.draft(DIGEST,row)
        self.register.sync()
        self.assertEqual(json.loads(self.path.read_text())['drafts'][0]['payload'],row)
        restarted=PaymentRegister(self.connect,self.path)
        self.assertEqual(restarted.rows(DIGEST),[row])
        self.assertFalse(restarted.complete(DIGEST))
        self.matcher.apply(row,DIGEST,invoice_state(self.matcher.candidates(row)[0]))
        restarted.finish(DIGEST,[row]);restarted.sync()
        saved=json.loads(self.path.read_text())
        self.assertTrue(PaymentRegister(self.connect,self.path).complete(DIGEST))
        self.assertIsNone(restarted.rows(DIGEST))
        self.assertEqual(saved['documents'][0]['payload'],[row])
        self.assertEqual(saved['drafts'],[])
        self.assertEqual(saved['links'][0]['source_digest'],DIGEST)

    def test_atomic_json_failure_preserves_old_json_and_committed_link(self):
        self.register.sync();before=self.path.read_bytes()
        row=bank_row()
        self.matcher.apply(row,DIGEST,invoice_state(self.matcher.candidates(row)[0]))
        self.register.finish(DIGEST,[row])
        with patch('payment_register.os.replace',side_effect=OSError('simulated locked file')):
            with self.assertRaises(OSError):self.register.sync()
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(list(self.root.glob('.payment-register-*')),[])
        self.assertIsNotNone(self.matcher.existing(row,DIGEST))
        self.assertTrue(self.register.complete(DIGEST))
        self.register.sync()
        self.assertEqual(len(json.loads(self.path.read_text())['links']),1)

    def test_corrupt_or_missing_mirror_rebuilds_from_authoritative_data(self):
        self.register.draft(DIGEST,bank_row())
        self.path.write_text('{broken')
        self.register.sync()
        self.assertEqual(len(json.loads(self.path.read_text())['drafts']),1)
        self.path.unlink();self.register.sync()
        self.assertEqual(len(json.loads(self.path.read_text())['drafts']),1)

    def test_content_and_company_isolation(self):
        self.register.finish(DIGEST,[bank_row()])
        self.assertFalse(self.register.complete('b'*64))
        other=match_factory(self.root/'other.sqlite');PaymentMatcher(other)
        register=PaymentRegister(other,self.root/'other.json')
        self.assertFalse(register.complete(DIGEST))
        self.assertIsNone(register.rows(DIGEST))

    def test_skip_evidence_persisted_without_financial_link(self):
        row=bank_row();row['status']='skipped'
        self.register.finish(DIGEST,[row]);self.register.sync()
        data=json.loads(self.path.read_text())
        self.assertEqual(data['documents'][0]['payload'][0]['status'],'skipped')
        self.assertEqual(data['links'],[])
