import tempfile
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from invoice_parser import (
    clean_customer_zone_text, clean_invoice_note, extract_customer_name,
    extract_invoice_sections, normalize_amount, parse_amount_value,
    parse_invoice_text, split_invoice_pages,
)


class InvoiceParserTests(unittest.TestCase):
    def test_uses_att_betala_gross_total_not_ex_vat_subtotal(self):
        text = """Fakturabelopp exkl moms\n5 250,00\nMoms 25 %\n1 312,50\nTotal exkl moms 5 250,00\nATT BETALA\n6 563,00 SEK"""
        self.assertEqual(parse_invoice_text(text)["amount"], 6563.0)

    def test_extracts_customer_from_street_address_block(self):
        text = """TADEGA AB\nFaktura\nLeveransadress\nProtector Försäkring\nSkador FE 50340\n832 82 Frösön\nProtector Försäkring ASA\nVästra Trädgårdsgatan 15\n111 53 Stockholm\nKundnr 841630700\nEr referens Mikael Lütz"""
        self.assertEqual(parse_invoice_text(text)["customer"], "Protector Försäkring ASA")

    def test_extracts_invoice_and_due_dates_and_description(self):
        text = """Fakturanummer 6258\nFakturadatum 2026-09-03\nFörfallodatum 2026-10-03\nATT BETALA 6 563,00 SEK\nArtikel Benämning Enhet Antal Summa\nHandelskammartjänst enligt ovan\nExkl moms 5 250,00"""
        parsed = parse_invoice_text(text)
        self.assertEqual(parsed["invoice_no"], "6258")
        self.assertEqual(parsed["invoice_date"], "2026-09-03")
        self.assertEqual(parsed["due_date"], "2026-10-03")
        self.assertEqual(parsed["note"], "Handelskammartjänst enligt ovan")

    def test_does_not_guess_net_subtotal_as_amount_when_payable_total_missing(self):
        text = "Total exkl moms 5 250,00\nMoms 1 312,50"
        self.assertEqual(parse_invoice_text(text)["amount"], 0.0)

    def test_detects_currency_next_to_payable_total(self):
        text = "Fakturanummer 7001\nATT BETALA\n1 234,50 EUR"
        parsed = parse_invoice_text(text)
        self.assertEqual(parsed["amount"], 1234.5)
        self.assertEqual(parsed["currency"], "EUR")

    def test_detects_explicit_currency_label(self):
        text = "Valuta: USD\nFakturanummer 7002\nATT BETALA 250,00"
        self.assertEqual(parse_invoice_text(text)["currency"], "USD")

    def test_normalizes_swedish_european_and_english_amount_formats(self):
        cases = {
            "12,50": 12.5,
            "12.50": 12.5,
            "1250.50": 1250.5,
            "1 234,56": 1234.56,
            "1.234,56": 1234.56,
            "1,234.56": 1234.56,
            "1,234": 1234.0,
            "1.234": 1234.0,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_amount(raw), expected)

    def test_reads_english_total_due_and_us_amount(self):
        text = """Invoice # INV-2045\nInvoice date: 2026-10-01\nDue date: 2026-10-15\nCurrency: GBP\nTotal due\n1,234.56\nDescription\nConsulting services"""
        parsed = parse_invoice_text(text)
        self.assertEqual(parsed["invoice_no"], "INV-2045")
        self.assertEqual(parsed["invoice_date"], "2026-10-01")
        self.assertEqual(parsed["due_date"], "2026-10-15")
        self.assertEqual(parsed["amount"], 1234.56)
        self.assertEqual(parsed["currency"], "GBP")
        self.assertEqual(parsed["note"], "Consulting services")

    def test_reads_amount_due_with_european_decimal(self):
        parsed = parse_invoice_text("Amount due: EUR 950,75")
        self.assertEqual(parsed["amount"], 950.75)
        self.assertEqual(parsed["currency"], "EUR")

    def test_reads_amount_before_payable_label_and_currency(self):
        parsed = parse_invoice_text("GBP 1,234.56 Total due")
        self.assertEqual(parsed["amount"], 1234.56)
        self.assertEqual(parsed["currency"], "GBP")

    def test_payable_amount_does_not_pick_invoice_number_or_date(self):
        parsed = parse_invoice_text("ATT BETALA\nFakturanummer 6258\n2026-10-31\n6 563,00 SEK")
        self.assertEqual(parsed["amount"], 6563.0)

    def test_invoice_hash_label_between_total_and_amount_is_skipped(self):
        parsed = parse_invoice_text("Total due\nInvoice # 2045\n1,234.56")
        self.assertEqual(parsed["invoice_no"], "2045")
        self.assertEqual(parsed["amount"], 1234.56)

    def test_payable_label_does_not_turn_vat_into_total(self):
        parsed = parse_invoice_text("ATT BETALA\nMoms 25 %\n1 312,50\nTotal exkl moms 5 250,00")
        self.assertEqual(parsed["amount"], 0.0)

    def test_grand_total_fallback_is_supported(self):
        parsed = parse_invoice_text("Grand total USD 800.25")
        self.assertEqual(parsed["amount"], 800.25)
        self.assertEqual(parsed["currency"], "USD")

    def test_zero_payable_total_does_not_fall_back_to_subtotal(self):
        parsed = parse_invoice_text("ATT BETALA 0,00 SEK\nTotal exkl moms 100,00")
        self.assertEqual(parsed["amount"], 0.0)

    def test_unique_euro_symbol_near_total_is_detected(self):
        parsed = parse_invoice_text("Total due € 1.234,56")
        self.assertEqual(parsed["amount"], 1234.56)
        self.assertEqual(parsed["currency"], "EUR")

    def test_payable_whole_amount_without_decimals(self):
        parsed = parse_invoice_text("ATT BETALA 6 563 SEK")
        self.assertEqual(parsed["amount"], 6563.0)

    def test_defaults_to_sek_when_no_currency_is_detectable(self):
        text = "Fakturanummer 7003\nATT BETALA 6 563,00"
        self.assertEqual(parse_invoice_text(text)["currency"], "SEK")

    def test_amount_zone_accepts_a_single_whole_amount(self):
        self.assertEqual(parse_amount_value("6 563 SEK"), 6563.0)
        self.assertEqual(parse_amount_value("Att betala\n1 250 SEK"), 1250.0)

    def test_amount_zone_uses_payable_total_instead_of_net_or_vat(self):
        text = "Netto 5 250,00\nMoms 1 312,50\nTotalt att betala 6 563,00"
        self.assertEqual(parse_amount_value(text), 6563.0)
        self.assertEqual(parse_amount_value("Summa inkl. moms 7 500,25"), 7500.25)

    def test_amount_zone_rejects_ambiguous_numbers(self):
        self.assertIsNone(parse_amount_value("5 250,00\n1 312,50\n6 563,00"))
        self.assertIsNone(parse_amount_value("Netto 5 250,00\nMoms 1 312,50"))
        self.assertEqual(parse_amount_value("Att betala 0,00 SEK"), 0.0)

    def test_explicit_avser_wins_over_earlier_table_and_keeps_following_lines(self):
        text = """Fakturanummer: 9001
Artikel Benämning Antal Summa
Felaktig tabelltext 100,00
Avser: Konsulttjänster för oktober
Andra raden med mer information
Netto 5 250,00
Moms 1 312,50
Att betala 6 563,00"""
        parsed = parse_invoice_text(text)
        self.assertEqual(parsed["note"], "Konsulttjänster för oktober Andra raden med mer information")
        self.assertEqual(parsed["amount"], 6563.0)

    def test_table_note_ignores_numeric_columns_and_supports_more_lines(self):
        text = """Beskrivning
Artikel Antal Enhet Pris
A123 1 st Konsulttjänst 5 250,00
Andra textraden
Tredje textraden
Fjärde textraden
Femte textraden
Netto 5 250,00
Att betala 6 563,00"""
        parsed = parse_invoice_text(text)
        self.assertEqual(
            parsed["note"],
            "Konsulttjänst Andra textraden Tredje textraden Fjärde textraden Femte textraden",
        )

    def test_note_cleanup_preserves_a_bare_year(self):
        self.assertEqual(clean_invoice_note("Medlemsavgift 2026"), "Medlemsavgift 2026")
        self.assertEqual(clean_invoice_note("Konsulttjänst 5250 SEK"), "Konsulttjänst")

    def test_extracts_customer_with_box_postbox_and_fe_addresses(self):
        box_invoice = (
            "NORDISK BILGLAS AB\nFaktura 7100\n"
            "LKAB Berg & Betong AB\nBox 952\n971 28 Luleå\n"
            "ATT BETALA 4 200,00 SEK"
        )
        fe_invoice = (
            "NORDISK BILGLAS AB\nFaktura 7101\n"
            "Trygg-Hansa Glasskador\nFE 380\n838 80 Frösön\n"
            "ATT BETALA 1 800,00 SEK"
        )
        self.assertEqual(parse_invoice_text(box_invoice)["customer"], "LKAB Berg & Betong AB")
        self.assertEqual(parse_invoice_text(fe_invoice)["customer"], "Trygg-Hansa Glasskador")

    def test_extracts_customer_with_care_of_and_digitless_rural_street(self):
        care_of_invoice = (
            "Fakturanummer 7102\n"
            "Pleione AB\nc/o Thomas Dahlin\nKungsgatan 4\n111 43 Stockholm\n"
            "ATT BETALA 2 500,00 SEK"
        )
        rural_invoice = (
            "Fakturanummer 7103\n"
            "Andreas Andersson\nByvägen\n733 92 Sala\n"
            "ATT BETALA 950,00 SEK"
        )
        self.assertEqual(parse_invoice_text(care_of_invoice)["customer"], "Pleione AB")
        self.assertEqual(parse_invoice_text(rural_invoice)["customer"], "Andreas Andersson")

    def test_prefers_fakturaadress_over_leveransadress_and_ignores_footer_sender(self):
        invoice = (
            "TADEGA AB\nFaktura\n"
            "Leveransadress\nVerkstaden Norr\nIndustrivägen 2\n972 54 Luleå\n"
            "Fakturaadress\nLinde Material Handling AB\nBox 1063\n701 10 Örebro\n"
            "Artikel Benämning Antal Summa\n Vindrutebyte 1 st 5 000,00\n"
            "ATT BETALA 5 000,00 SEK\n"
            "Postadress\nExempelbolaget AB\nStorgatan 1\n111 22 Stockholm"
        )
        self.assertEqual(parse_invoice_text(invoice)["customer"], "Linde Material Handling AB")

        no_customer_only_footer = (
            "TADEGA AB\nFaktura 7200\nFakturadatum 2026-11-01\nKundnr 841630700\n"
            "ATT BETALA 1 250,00 SEK\n"
            "Postadress\nExempelbolaget AB\nStorgatan 1\n111 22 Stockholm"
        )
        self.assertEqual(parse_invoice_text(no_customer_only_footer)["customer"], "")

    def test_clean_customer_zone_strips_labels_and_sublines(self):
        self.assertEqual(
            clean_customer_zone_text("Fakturaadress\nLKAB Berg & Betong AB\nBox 952\n971 28 Luleå"),
            "LKAB Berg & Betong AB",
        )
        self.assertEqual(
            clean_customer_zone_text("Kund: Genberg Art & Design"),
            "Genberg Art & Design",
        )
        self.assertEqual(extract_customer_name("Kundnr: 841630700\nInvoice to:\nTomas Wistrand Produktion Aktiebolag"), "Tomas Wistrand Produktion Aktiebolag")

    def test_spatial_two_column_pdf_recovers_right_window_envelope_customer(self):
        import fitz

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "two_col.pdf"
            doc = fitz.open()
            page = doc.new_page(width=595, height=842)
            # Row-by-row insertion interleaves left metadata and right C5 window-envelope
            page.insert_text((40, 120), "Fakturadatum: 2026-11-01")
            page.insert_text((320, 120), "Andreas Andersson")
            page.insert_text((40, 135), "Förfallodatum: 2026-12-01")
            page.insert_text((320, 135), "Storgatan 12")
            page.insert_text((40, 150), "Kundnr: 10542")
            page.insert_text((320, 150), "733 31 Sala")
            page.insert_text((40, 175), "Fakturanummer: 9901")
            page.insert_text((40, 260), "ATT BETALA 1 500,00 SEK")
            doc.save(pdf_path)
            doc.close()

            sections = extract_invoice_sections(str(pdf_path))
            self.assertEqual(len(sections), 1)
            parsed = parse_invoice_text(sections[0].text)
            self.assertEqual(parsed["customer"], "Andreas Andersson")
            self.assertEqual(parsed["invoice_no"], "9901")
            self.assertEqual(parsed["amount"], 1500.0)


class MultiInvoicePdfTests(unittest.TestCase):
    def test_two_single_page_invoices_are_split(self):
        sections = split_invoice_pages([
            "Fakturanummer 8001\nFörfallodatum 2026-11-01\nATT BETALA 100,00 SEK",
            "Fakturanummer 8002\nFörfallodatum 2026-11-02\nATT BETALA 200,00 SEK",
        ])
        self.assertEqual([section.page_indexes for section in sections], [(0,), (1,)])
        self.assertEqual([parse_invoice_text(section.text)["amount"] for section in sections], [100.0, 200.0])

    def test_continuation_pages_stay_with_their_invoice(self):
        sections = split_invoice_pages([
            "Fakturanummer 8101\nFakturadatum 2026-10-01\nBeskrivning\nFörsta sidans arbete",
            "Fakturanummer 8101\nFortsättning\nBeskrivning\nAndra sidans arbete\nATT BETALA 300,00 SEK",
            "Fakturanummer 8102\nFörfallodatum 2026-11-15\nATT BETALA 450,00 SEK",
        ])
        self.assertEqual([section.page_indexes for section in sections], [(0, 1), (2,)])
        first = parse_invoice_text(sections[0].text)
        self.assertEqual(first["invoice_no"], "8101")
        self.assertEqual(first["amount"], 300.0)
        self.assertIn("Andra sidans arbete", sections[0].text)

    def test_page_without_repeated_number_is_a_continuation(self):
        sections = split_invoice_pages([
            "Fakturanummer 8201\nBeskrivning\nFörsta sidan",
            "Specifikation fortsättning\nBeskrivning\nAndra sidan\nATT BETALA 500,00 SEK",
            "Fakturanummer 8202\nATT BETALA 600,00 SEK",
        ])
        self.assertEqual([section.page_indexes for section in sections], [(0, 1), (2,)])

    def test_defaults_to_one_invoice_per_page_unless_multipage_is_stated(self):
        sections = split_invoice_pages([
            "Kund: Alfa AB\nATT BETALA 100,00 SEK",
            "Kund: Beta AB\nATT BETALA 200,00 SEK",
            "Sida 1(2)\nFakturanummer 8501\nKund: Gamma AB\nDelrad 1",
            "2(2)\nSlutrad\nATT BETALA 300,00 SEK",
            "1/1\nKund: Delta AB\nATT BETALA 400,00 SEK",
        ])
        self.assertEqual([section.page_indexes for section in sections], [(0,), (1,), (2, 3), (4,)])

    def test_pdf_extraction_keeps_page_boundaries_and_closes_document(self):
        page_texts = [
            "Fakturanummer 8301\nATT BETALA 700,00 SEK",
            "Fakturanummer 8302\nATT BETALA 800,00 SEK",
        ]

        class FakePage:
            def __init__(self, text):
                self.text = text

            def get_text(self, mode):
                self.mode = mode
                return self.text

        class FakeDocument:
            def __init__(self):
                self.pages = [FakePage(text) for text in page_texts]
                self.closed = False

            def __iter__(self):
                return iter(self.pages)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.closed = True

        document = FakeDocument()
        fake_fitz = types.ModuleType("fitz")
        fake_fitz.open = lambda path: document
        with patch.dict(sys.modules, {"fitz": fake_fitz}):
            sections = extract_invoice_sections("bundled.pdf")
        self.assertTrue(document.closed)
        self.assertEqual([section.page_indexes for section in sections], [(0,), (1,)])
        self.assertEqual([parse_invoice_text(section.text)["invoice_no"] for section in sections], ["8301", "8302"])

    def test_extracts_payment_terms_and_derives_due_date_when_missing(self):
        from invoice_parser import extract_payment_terms, parse_payment_terms_days

        # Explicit payment terms + missing due_date -> computes due_date = invoice_date + days
        parsed = parse_invoice_text(
            "Faktura 9401\n"
            "Kundnamn: Nordisk Teknik AB\n"
            "Fakturadatum: 2026-11-01\n"
            "Betalningsvillkor: 30 dagar netto\n"
            "Att betala: 4 500,00 SEK\n"
        )
        self.assertEqual(parsed["customer"], "Nordisk Teknik AB")
        self.assertEqual(parsed["payment_terms"], "30 dagar netto")
        self.assertEqual(parsed["invoice_date"], "2026-11-01")
        self.assertEqual(parsed["due_date"], "2026-12-01")

        # Explicit due_date on the PDF always takes precedence over derived days
        explicit = parse_invoice_text(
            "Faktura 9402\n"
            "Fakturaadress:\n"
            "Svenska Bygg & Tak AB\n"
            "Storgatan 12\n"
            "111 22 Stockholm\n"
            "Fakturadatum: 2026-11-01\n"
            "Förfallodatum: 2026-11-20\n"
            "Bet.villkor: 15 dagar netto Dröjsmålsränta: 8%\n"
            "Summa att betala: 2 250,00 kr\n"
        )
        self.assertEqual(explicit["customer"], "Svenska Bygg & Tak AB")
        self.assertEqual(explicit["payment_terms"], "15 dagar netto")
        self.assertEqual(explicit["due_date"], "2026-11-20")

        # Multi-line & English & immediate payment terms
        self.assertEqual(extract_payment_terms("Betalningsvillkor\nDröjsmålsränta 8%\n10 dagar netto"), "10 dagar netto")
        self.assertEqual(extract_payment_terms("Payment terms: Net 14 days"), "Net 14 days")
        self.assertEqual(parse_payment_terms_days("Net 14 days"), 14)
        self.assertEqual(parse_payment_terms_days("Omgående"), 0)

    def test_two_column_pdf_recovers_both_customer_and_payment_terms(self):
        import fitz

        doc = fitz.open()
        try:
            page = doc.new_page(width=595, height=842)
            # Left column: metadata where label and value are separated across Y rows
            page.insert_text((40, 80), "Exempelbolaget AB")
            page.insert_text((40, 110), "Fakturanummer: 9505")
            page.insert_text((40, 130), "Fakturadatum: 2026-11-05")
            page.insert_text((40, 150), "Betalningsvillkor")
            page.insert_text((40, 168), "20 dagar netto")
            # Right column at overlapping Y coordinates: customer recipient block
            page.insert_text((320, 130), "Kund:")
            page.insert_text((320, 150), "Mälardalen Maskin AB")
            page.insert_text((320, 168), "Industrivägen 4")
            page.insert_text((320, 186), "721 30 Västerås")
            page.insert_text((40, 500), "Att betala 6 800,00 SEK")
            pdf_bytes = doc.tobytes()
        finally:
            doc.close()

        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "twocol.pdf"
            pdf_path.write_bytes(pdf_bytes)
            sections = extract_invoice_sections(pdf_path)
        self.assertEqual(len(sections), 1)
        parsed = parse_invoice_text(sections[0].text)
        self.assertEqual(parsed["customer"], "Mälardalen Maskin AB")
        self.assertEqual(parsed["payment_terms"], "20 dagar netto")
        self.assertEqual(parsed["due_date"], "2026-11-25")

    def test_fortnox_stacked_column_headers_preserve_invoice_text(self):
        fortnox_text = (
            "Exempelbolaget AB\n"
            "Faktura 6480\n"
            "Kund:\n"
            "Svenssons Åkeri AB\n"
            "Storgatan 8\n"
            "702 10 Örebro\n"
            "Fakturadatum: 2026-11-10\n"
            "Betalningsvillkor: 10 dagar netto\n"
            "Artikelnr\n"
            "Benämning\n"
            "Levererat antal\n"
            "À-pris\n"
            "Enhet\n"
            "Moms\n"
            "Totalt\n"
            "Byte av vindruta reg.nr ABC 123\n"
            "1 st\n"
            "1 951,20\n"
            "25%\n"
            "2 439,00\n"
            "Kalibrering kamera\n"
            "Summa exkl. moms 1 951,20\n"
            "Moms 25% 487,80\n"
            "Att betala 2 439,00 SEK\n"
            "Varan förblir vår egendom tills full betalning erlagts.\n"
        )
        parsed = parse_invoice_text(fortnox_text)
        self.assertEqual(parsed["customer"], "Svenssons Åkeri AB")
        self.assertEqual(parsed["payment_terms"], "10 dagar netto")
        self.assertEqual(parsed["due_date"], "2026-11-20")
        self.assertEqual(parsed["note"], "Byte av vindruta reg.nr ABC 123 Kalibrering kamera")

    def test_fortnox_horizontal_summary_boxes_pick_att_betala_incl_vat_and_strip_lev_ant(self):
        # Exact Fortnox layout (e.g. LimoEurope faktura 6479): PyMuPDF plain text
        # emits all four summary box headers first and then all four amounts, and
        # table headers use "Benämning | Lev ant | Enh | À-pris | Summa".
        limoeurope_text = (
            "LimoEurope\n"
            "FAKTURA\n"
            "Fakturanummer\n"
            "6479\n"
            "Fakturadatum\n"
            "2026-11-12\n"
            "Förfallodatum\n"
            "2026-11-22\n"
            "Betalningsvillkor\n"
            "10 dagar netto\n"
            "Faktureringsadress\n"
            "Andreas Andersson\n"
            "Sveavägen 10\n"
            "111 57 Stockholm\n"
            "Benämning\n"
            "Lev ant\n"
            "Enh\n"
            "À-pris\n"
            "Summa\n"
            "Exkl. moms\n"
            "Moms\n"
            "Öresavrundning\n"
            "Att betala\n"
            "12 700,00\n"
            "3 175,00\n"
            "0,00\n"
            "15 875,00\n"
        )
        parsed = parse_invoice_text(limoeurope_text)
        self.assertEqual(parsed["invoice_no"], "6479")
        self.assertEqual(parsed["customer"], "Andreas Andersson")
        self.assertEqual(parsed["payment_terms"], "10 dagar netto")
        self.assertEqual(parsed["amount"], 15875.0)
        self.assertEqual(parsed["note"], "")

    def test_fortnox_pdf_spatial_boxes_and_lev_ant_with_real_fitz_coordinates(self):
        import fitz

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "faktura_6479.pdf"
            doc = fitz.open()
            page = doc.new_page(width=595, height=842)
            page.insert_text((45, 55), "LimoEurope", fontsize=14)
            page.insert_text((380, 55), "FAKTURA", fontsize=14)
            page.insert_text((380, 80), "Fakturanummer: 6479", fontsize=10)
            page.insert_text((380, 96), "Fakturadatum: 2026-11-12", fontsize=10)
            page.insert_text((380, 112), "Förfallodatum: 2026-11-22", fontsize=10)
            page.insert_text((380, 128), "Betalningsvillkor: 10 dagar netto", fontsize=10)
            page.insert_text((380, 155), "Kund:", fontsize=10)
            page.insert_text((380, 170), "Andreas Andersson", fontsize=10)
            page.insert_text((380, 184), "Sveavägen 10", fontsize=10)
            page.insert_text((380, 198), "111 57 Stockholm", fontsize=10)
            # Table headers side-by-side
            page.insert_text((45, 290), "Benämning", fontsize=9)
            page.insert_text((280, 290), "Lev ant", fontsize=9)
            page.insert_text((340, 290), "Enh", fontsize=9)
            page.insert_text((390, 290), "À-pris", fontsize=9)
            page.insert_text((490, 290), "Summa", fontsize=9)
            # Invoice row description
            page.insert_text((45, 310), "Chaufförstjänst VIP Arlanda", fontsize=10)
            page.insert_text((285, 310), "1", fontsize=10)
            page.insert_text((340, 310), "st", fontsize=10)
            page.insert_text((390, 310), "12 700,00", fontsize=10)
            page.insert_text((490, 310), "12 700,00", fontsize=10)
            # Bottom 4 summary boxes side-by-side at identical Y
            page.insert_text((45, 700), "Exkl. moms", fontsize=9)
            page.insert_text((180, 700), "Moms", fontsize=9)
            page.insert_text((310, 700), "Öresavrundning", fontsize=9)
            page.insert_text((455, 700), "Att betala SEK", fontsize=9)
            page.insert_text((45, 718), "12 700,00", fontsize=11)
            page.insert_text((180, 718), "3 175,00", fontsize=11)
            page.insert_text((310, 718), "0,00", fontsize=11)
            page.insert_text((455, 718), "15 875,00", fontsize=11)
            doc.save(str(pdf_path))
            doc.close()

            sections = extract_invoice_sections(pdf_path)
            self.assertEqual(len(sections), 1)
            guessed = parse_invoice_text(sections[0].text)
            self.assertEqual(guessed["invoice_no"], "6479")
            self.assertEqual(guessed["customer"], "Andreas Andersson")
            self.assertEqual(guessed["payment_terms"], "10 dagar netto")
            self.assertEqual(guessed["amount"], 15875.0)
            self.assertEqual(guessed["currency"], "SEK")
            self.assertEqual(guessed["note"], "Chaufförstjänst VIP Arlanda")


if __name__ == "__main__":
    unittest.main()
