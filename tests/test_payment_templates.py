"""Synthetic payment documents only; preview never touches the ledger."""
import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import fitz

from payment_templates import FIELDS, TemplateStore, preview_page, validate_layout
from app_info import PYTHON_PACKAGE_REQUIRED_FILES


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def factory(path):
    return lambda: sqlite3.connect(path, factory=ClosingConnection)


def rectangle(page, text):
    rect = page.search_for(text)[0] * page.rotation_matrix
    return [(rect.x0-1)/page.rect.width, (rect.y0-1)/page.rect.height,
            (rect.x1+1)/page.rect.width, (rect.y1+1)/page.rect.height]


def example_document():
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40,100), 'INV-4242')
    page.insert_text((40,140), '1 250,00 SEK')
    page.insert_text((40,180), '2026-11-25')
    page.insert_text((40,220), 'TX-987654')
    page.insert_text((40,260), 'IGNORE-ME')
    page = doc.new_page(width=600,height=800)
    page.insert_text((40,100), 'ATTACHMENT-ONLY')
    return doc


class PaymentTemplateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.connect = factory(Path(self.temp.name)/'first.sqlite')
        self.store = TemplateStore(self.connect,seed_defaults=False)
        self.document = example_document()
        self.addCleanup(self.document.close)
        self.layout = {'format':1, 'ignored_pages':[], 'zones':[
            {'page':0,'field':'reference','rect':rectangle(self.document[0],'INV-4242')},
            {'page':0,'field':'amount','rect':rectangle(self.document[0],'1 250,00 SEK')},
            {'page':0,'field':'date','rect':rectangle(self.document[0],'2026-11-25')},
            {'page':0,'field':'transaction_id','rect':rectangle(self.document[0],'TX-987654')}]}

    def test_preview_reads_only_selected_fields_as_raw_text(self):
        values = preview_page(self.document, self.layout, 0)
        self.assertEqual(values, {'reference':'INV-4242','amount':'1 250,00 SEK',
                                  'date':'2026-11-25','transaction_id':'TX-987654'})
        self.assertNotIn('IGNORE-ME', str(values))
        self.assertEqual(preview_page(self.document,self.layout,1),{})

    def test_ignored_areas_take_precedence_even_when_only_part_of_word_overlaps(self):
        zone = copy.deepcopy(self.layout['zones'][0])
        zone['field'] = 'ignore'
        zone['rect'][2] = (zone['rect'][0]+zone['rect'][2])/2
        self.layout['zones'].append(zone)
        values = preview_page(self.document,self.layout,0)
        self.assertEqual(values['reference'],'')
        self.assertEqual(values['amount'],'1 250,00 SEK')

    def test_multiple_ignore_zones_and_whole_pages_are_preserved(self):
        self.layout['ignored_pages'] = [0,1]
        self.layout['zones'] += [dict(z,field='ignore') for z in self.layout['zones'][:2]]
        identity = self.store.save(None,'Bank Example',self.layout)
        self.assertEqual(self.store.load(identity),('Bank Example',self.layout))
        self.assertEqual(preview_page(self.document,self.layout,0),{})

    def test_rotated_page_uses_displayed_coordinates(self):
        self.document[0].set_rotation(90)
        layout = {'format':1,'ignored_pages':[],'zones':[
            {'page':0,'field':'reference','rect':rectangle(self.document[0],'INV-4242')}]}
        self.assertEqual(preview_page(self.document,layout,0),{'reference':'INV-4242'})
        layout['zones'].append(dict(layout['zones'][0],field='ignore'))
        self.assertEqual(preview_page(self.document,layout,0),{'reference':''})

    def test_missing_pages_fail_closed_instead_of_reading_another_page(self):
        self.layout['zones'][0]['page']=9
        with self.assertRaises(ValueError):
            preview_page(self.document,self.layout,0)

    def test_negative_or_noninteger_page_cannot_select_a_different_page(self):
        for page in (-1,True,1.5,99):
            with self.subTest(page=page),self.assertRaises(ValueError):
                preview_page(self.document,self.layout,page)

    def test_blank_image_document_does_not_invent_a_value_or_run_ocr(self):
        with fitz.open() as doc:
            doc.new_page(width=600,height=800)
            self.assertEqual(preview_page(doc,self.layout,0)['reference'],'')

    def test_company_local_roundtrip_rename_delete_and_duplicate_protection(self):
        identity = self.store.save(None,'Bank Example',self.layout)
        other = TemplateStore(factory(Path(self.temp.name)/'second.sqlite'),seed_defaults=False)
        self.assertEqual(other.list(),[])
        self.assertEqual(self.store.load(identity),('Bank Example',self.layout))
        with self.assertRaises(ValueError):
            self.store.save(None,'BANK EXAMPLE',self.layout)
        self.assertEqual(self.store.save(identity,'Renamed',self.layout),identity)
        self.assertEqual(self.store.list(),[(identity,'Renamed')])
        with self.assertRaises(ValueError):
            other.load(identity)
        self.store.delete(identity)
        self.assertEqual(self.store.list(),[])
        with self.assertRaises(ValueError):
            self.store.load(identity)
        with self.assertRaises(ValueError):
            self.store.save(identity,'Missing',self.layout)

    def test_more_than_ten_named_templates_persist_and_remain_editable(self):
        identities=[self.store.save(None,f'Bank {number:02d}',self.layout) for number in range(15)]
        reopened=TemplateStore(self.connect,seed_defaults=False)
        self.assertEqual(len(reopened.list()),15)
        for identity in identities:
            self.assertEqual(reopened.load(identity)[1],self.layout)
        reopened.save(identities[10],'Bank updated',self.layout)
        self.assertEqual(reopened.load(identities[10])[0],'Bank updated')
        self.assertEqual(len(reopened.list()),15)
        self.assertEqual(reopened.example_count(identities[10]),0)

    def test_invalid_layouts_fail_and_do_not_overwrite_saved_template(self):
        identity = self.store.save(None,'Bank Example',self.layout)
        invalid = [None, {}, dict(self.layout,format=2),dict(self.layout,format=True),
                   dict(self.layout,ignored_pages=[True]),dict(self.layout,zones='invalid')]
        for field,value in [('field','unknown'),('field',[]),('page',-1),('page',True),
                            ('rect',[0,0,1,float('nan')]),('rect',[0,0,2,1]),
                            ('rect',[0,0,0,1]),('rect',[True,0,1,1])]:
            layout = copy.deepcopy(self.layout)
            layout['zones'][0][field] = value
            invalid.append(layout)
        invalid.append(dict(self.layout,zones=self.layout['zones']*2))
        for layout in invalid:
            with self.subTest(layout=layout),self.assertRaises(ValueError):
                self.store.save(identity,'Changed',layout)
        self.assertEqual(self.store.load(identity),('Bank Example',self.layout))

    def test_no_blank_or_control_names_or_empty_layout(self):
        for name in ('','  ','x'*101,'bad\nname'):
            with self.subTest(name=name),self.assertRaises(ValueError):
                self.store.save(None,name,self.layout)
        with self.assertRaises(ValueError):
            self.store.save(None,'Empty',dict(self.layout,zones=[]))
        self.assertEqual(self.store.list(),[])

    def test_corrupt_stored_layout_is_reported_not_reset(self):
        identity = self.store.save(None,'Bank Example',self.layout)
        with self.connect() as db:
            db.execute('UPDATE payment_pdf_templates SET layout=? WHERE id=?',('invalid',identity))
        with self.assertRaises(json.JSONDecodeError):
            self.store.load(identity)
        self.assertEqual(len(self.store.list()),1)

    def test_preview_and_template_saves_never_modify_invoice_or_payment_data(self):
        with self.connect() as db:
            db.execute('CREATE TABLE invoices(id INTEGER PRIMARY KEY,paid INTEGER)')
            db.execute('INSERT INTO invoices VALUES(1,0)')
        before = self.document.tobytes(no_new_id=True)
        identity = self.store.save(None,'Bank Example',self.layout)
        preview_page(self.document,self.store.load(identity)[1],0)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT * FROM invoices').fetchall(),[(1,0)])
        self.assertEqual(self.document.tobytes(no_new_id=True),before)

    def test_modules_ship_in_required_update_package(self):
        for name in ('payment_templates.py','payment_template_ui.py','payment_watch.py'):
            self.assertIn(name,PYTHON_PACKAGE_REQUIRED_FILES)
        self.assertIn('ignore',FIELDS)
