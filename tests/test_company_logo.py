"""Synthetic vector logos only: ownership, safe replacement and print layout."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import fitz
import company_logo
import ledger_export
from company_profiles import CompanyRegistry
from app_backup import BackupPaths, create_backup, restore_backup

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="50" viewBox="0 0 200 50"><rect width="200" height="50" fill="#ff00ff"/></svg>'


class CompanyLogoTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.svg=self.root/'source.svg';self.svg.write_bytes(SVG)
        self.folder=self.root/'svg'

    def test_owned_copy_survives_source_deletion_and_removal_keeps_supplier_logos(self):
        target=company_logo.set_logo(self.folder,self.svg)
        self.assertNotEqual(target,self.svg)
        self.assertEqual(company_logo.configured_logo(self.folder),target)
        supplier=self.folder/'supplier.svg';supplier.write_bytes(SVG)
        self.svg.unlink()
        drawing=company_logo.read_drawing(target)
        self.assertAlmostEqual(drawing.width/drawing.height,4)
        self.assertGreater(drawing.width,0)
        company_logo.remove_logo(self.folder)
        self.assertIsNone(company_logo.configured_logo(self.folder))
        self.assertEqual(supplier.read_bytes(),SVG)

    def test_company_paths_are_isolated_and_rename_keeps_logo(self):
        registry=CompanyRegistry(self.root/'data')
        a=registry.create('Example One');b=registry.create('Example Two')
        one=registry.paths(a.id,self.root);two=registry.paths(b.id,self.root)
        target=company_logo.set_logo(one.svg_dir,self.svg)
        self.assertIsNone(company_logo.configured_logo(two.svg_dir))
        registry.rename(a.id,'Renamed')
        self.assertEqual(company_logo.configured_logo(registry.paths(a.id,self.root).svg_dir),target)
        self.assertEqual(registry.current().id,'default')

    def test_invalid_or_external_svg_never_replaces_working_logo_or_fetches_resources(self):
        target=company_logo.set_logo(self.folder,self.svg);before=target.read_bytes()
        invalid=[b'not xml', b'<html/>', b'<svg width="0" height="0"/>',
                 b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///private">]><svg>&x;</svg>',
                 b'<svg><script>alert(1)</script></svg>',
                 b'<svg><image href="https://invalid.example/image.png"/></svg>',
                 b'<svg><use href="file:///private.svg#id"/></svg>',
                 b'<svg><style>@import "https://invalid.example/style";</style></svg>',
                 b'<svg><path style="fill:url(https://invalid.example/x)"/></svg>',
                 b'<svg><g onclick="run()"/></svg>',
                 b'<svg xml:base="https://invalid.example/"><use href="#x"/></svg>']
        for data in invalid:
            self.svg.write_bytes(data)
            with self.subTest(data=data),self.assertRaises(ValueError):company_logo.set_logo(self.folder,self.svg)
            self.assertEqual(target.read_bytes(),before)
        self.svg.write_bytes(invalid[3])
        with patch('svglib.svglib.svg2rlg') as render,self.assertRaises(ValueError):
            company_logo.set_logo(self.folder,self.svg)
        render.assert_not_called()

    def test_local_vector_stylesheets_are_supported_but_not_imported_resources(self):
        self.svg.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"><style>.brand { fill: #ff00ff; }</style><rect class="brand" width="100" height="50"/></svg>')
        target=company_logo.set_logo(self.folder,self.svg)
        self.assertIsNotNone(company_logo.read_drawing(target))
        before=target.read_bytes()
        self.svg.write_bytes(b'<svg><style>.brand {fill:url(https://invalid.example/x);}</style><rect class="brand"/></svg>')
        with patch('svglib.svglib.svg2rlg') as render,self.assertRaises(ValueError):
            company_logo.set_logo(self.folder,self.svg)
        render.assert_not_called()
        self.assertEqual(target.read_bytes(),before)

    def test_failed_atomic_write_preserves_old_logo_and_cleans_temporary(self):
        target=company_logo.set_logo(self.folder,self.svg);before=target.read_bytes()
        with patch.object(company_logo.os,'replace',side_effect=PermissionError('locked')),self.assertRaises(PermissionError):
            company_logo.set_logo(self.folder,self.svg)
        self.assertEqual(target.read_bytes(),before)
        self.assertEqual(list(target.parent.glob('.ledger-logo-*')),[])

    def test_svg_size_and_extension_are_checked(self):
        self.svg.write_bytes(b'x'*(company_logo.MAX_SVG_BYTES+1))
        with self.assertRaises(ValueError):company_logo.set_logo(self.folder,self.svg)
        png=self.root/'logo.png';png.write_bytes(SVG)
        with self.assertRaises(ValueError):company_logo.set_logo(self.folder,png)
        self.assertIsNone(company_logo.configured_logo(self.folder))

    def test_symlink_cannot_redirect_a_company_logo(self):
        self.folder.mkdir()
        other=self.root/'other';other.mkdir()
        try:(self.folder/'company-profile').symlink_to(other,target_is_directory=True)
        except OSError as exc:self.skipTest(f'Symlink permission unavailable: {exc}')
        with self.assertRaises(ValueError):company_logo.set_logo(self.folder,self.svg)
        self.assertEqual(list(other.iterdir()),[])

    def test_vector_logo_and_company_name_on_every_page_above_ledger(self):
        target=company_logo.set_logo(self.folder,self.svg)
        rows=[dict(invoice_no=f'LEDGER-{i}',customer='Example Customer',amount=100,paid=0,balance=100,currency='SEK',due_date='2026-11-01') for i in range(100)]
        pdf=self.root/'ledger.pdf'
        ledger_export.write(pdf,rows,logo_path=target,company_name='Example & Company')
        with fitz.open(pdf) as doc:
            self.assertGreater(len(doc),1)
            for page in doc:
                self.assertIn('Example & Company',page.get_text())
                logos=[d['rect'] for d in page.get_drawings() if d.get('fill')==(1.0,0.0,1.0)]
                self.assertEqual(len(logos),1)
                logo=logos[0]
                self.assertAlmostEqual(logo.width/logo.height,4,places=3)
                self.assertLessEqual(logo.width,55*72/25.4+.1)
                self.assertLessEqual(logo.height,18*72/25.4+.1)
                for word in page.get_text('words'):
                    if word[4].startswith('LEDGER-'):self.assertGreater(word[1],logo.y1)
                self.assertEqual(page.get_images(),[])

    def test_bad_selected_logo_does_not_destroy_existing_report_and_csv_is_unaffected(self):
        pdf=self.root/'ledger.pdf';pdf.write_bytes(b'existing report')
        bad=self.root/'bad.svg';bad.write_bytes(b'bad')
        with self.assertRaises(ValueError):ledger_export.write(pdf,[{}],logo_path=bad)
        self.assertEqual(pdf.read_bytes(),b'existing report')
        self.assertEqual(list(self.root.glob('.paypamin-ledger-*')),[])
        csv=self.root/'ledger.csv'
        self.assertEqual(ledger_export.write(csv,[{}],logo_path=bad),1)

    def test_nested_managed_logo_is_included_in_backup_restore(self):
        db=self.root/'data.sqlite3'
        with closing(sqlite3.connect(db)) as connection, connection:
            connection.execute('CREATE TABLE settings(key TEXT,value TEXT)')
            connection.execute('CREATE TABLE invoices(id INTEGER PRIMARY KEY)')
        (self.root/'export').mkdir()
        paths=BackupPaths(db,self.root/'export',self.folder,self.root/'safety')
        target=company_logo.set_logo(self.folder,self.svg)
        before=target.read_bytes()
        backup=create_backup(self.root/'backup.zip',paths)
        company_logo.remove_logo(self.folder)
        restore_backup(backup,paths)
        self.assertEqual(company_logo.configured_logo(self.folder).read_bytes(),before)
