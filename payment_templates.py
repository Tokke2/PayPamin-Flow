"""Company-local, read-only payment PDF templates. Never changes invoices.

Rectangles use displayed (rotation-aware), normalized page coordinates.
Only explicitly selected words are read; ignore rectangles take precedence.
The preview is raw text, not an approved or booked payment.
"""
from __future__ import annotations

import json
import math
import unicodedata
from uuid import uuid4

from i18n import _

FIELDS = {
    'reference': 'OCR / fakturanummer',
    'amount': 'Inbetalt belopp',
    'date': 'Betalningsdatum',
    'transaction_id': 'Transaktions-ID',
    'payer': 'Betalare',
    'recipient': 'Mottagare / konto',
    'currency': 'Valuta',
    'ignore': 'Ignorera område',
}


def validate_layout(layout):
    """Reject corrupt/unknown layouts rather than reading a different area."""
    if not isinstance(layout, dict) or type(layout.get('format')) is not int or layout.get('format') != 1:
        raise ValueError(_('Ogiltig betalningsmall.'))
    zones = layout.get('zones')
    ignored = layout.get('ignored_pages')
    if not isinstance(zones, list) or len(zones) > 500 or not isinstance(ignored, list):
        raise ValueError(_('Ogiltig betalningsmall.'))
    def page_number(value):
        return type(value) is int and 0 <= value < 10000
    if len(ignored) > 10000 or any(not page_number(page) for page in ignored):
        raise ValueError(_('Ogiltig betalningsmall.'))
    result = {'format': 1, 'zones': [], 'ignored_pages': sorted(set(ignored))}
    seen = set()
    for zone in zones:
        if not isinstance(zone, dict) or not isinstance(zone.get('field'), str) or zone.get('field') not in FIELDS or not page_number(zone.get('page')):
            raise ValueError(_('Ogiltig betalningsmall.'))
        rect = zone.get('rect')
        if (not isinstance(rect, (list, tuple)) or len(rect) != 4
                or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1 for v in rect)
                or rect[0] >= rect[2] or rect[1] >= rect[3]):
            raise ValueError(_('Ogiltig betalningsmall.'))
        key = (zone['page'], zone['field'])
        if zone['field'] != 'ignore' and key in seen:
            raise ValueError(_('Ogiltig betalningsmall.'))
        seen.add(key)
        result['zones'].append({'field': zone['field'], 'page': zone['page'], 'rect': list(rect)})
    return result


class TemplateStore:
    """Uses the active company's connection factory, never a shared file."""
    def __init__(self, connect):
        self.connect = connect
        with connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS payment_pdf_templates (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT UNIQUE NOT NULL,
                layout TEXT NOT NULL)''')

    def list(self):
        with self.connect() as db:
            rows = db.execute('SELECT id,name FROM payment_pdf_templates ORDER BY name_key').fetchall()
        return [(row[0], row[1]) for row in rows]

    def load(self, identity):
        with self.connect() as db:
            row = db.execute('SELECT name,layout FROM payment_pdf_templates WHERE id=?', (identity,)).fetchone()
        if row is None:
            raise ValueError(_('Betalningsmallen finns inte.'))
        return row[0], validate_layout(json.loads(row[1]))

    def save(self, identity, name, layout):
        name = str(name).strip()
        if not 1 <= len(name) <= 100 or any(unicodedata.category(c).startswith('C') for c in name):
            raise ValueError(_('Ange ett mallnamn med 1–100 synliga tecken.'))
        layout = validate_layout(layout)
        if not layout['zones']:
            raise ValueError(_('Markera minst ett område innan du sparar.'))
        with self.connect() as db:
            if identity is not None and not db.execute('SELECT 1 FROM payment_pdf_templates WHERE id=?', (identity,)).fetchone():
                raise ValueError(_('Betalningsmallen finns inte.'))
            duplicate = db.execute('SELECT id FROM payment_pdf_templates WHERE name_key=?', (name.casefold(),)).fetchone()
            if duplicate and duplicate[0] != identity:
                raise ValueError(_('En betalningsmall med det namnet finns redan.'))
            identity = identity or uuid4().hex
            db.execute('''INSERT INTO payment_pdf_templates(id,name,name_key,layout) VALUES(?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,name_key=excluded.name_key,layout=excluded.layout''',
                       (identity, name, name.casefold(), json.dumps(layout, ensure_ascii=False, allow_nan=False)))
        return identity

    def delete(self, identity):
        with self.connect() as db:
            db.execute('DELETE FROM payment_pdf_templates WHERE id=?', (identity,))


def preview_page(document, layout, page_index):
    """Return raw selected field text, excluding *any* word touching an ignore.

    No OCR fallback, inferred references, amount parsing, invoice matching or
    ledger writes. One fixed set of fields per page, not repeated table rows.
    """
    import fitz
    layout = validate_layout(layout)
    if type(page_index) is not int or not 0 <= page_index < len(document):
        raise ValueError(_('Mallen hänvisar till en sida som saknas i PDF:en.'))
    if any(zone['page'] >= len(document) for zone in layout['zones']) or any(p >= len(document) for p in layout['ignored_pages']):
        raise ValueError(_('Mallen hänvisar till en sida som saknas i PDF:en.'))
    if page_index in layout['ignored_pages']:
        return {}
    page = document[page_index]
    def absolute(rect):
        return fitz.Rect(rect[0]*page.rect.width, rect[1]*page.rect.height,
                         rect[2]*page.rect.width, rect[3]*page.rect.height)
    zones = [zone for zone in layout['zones'] if zone['page'] == page_index]
    ignores = [absolute(zone['rect']) for zone in zones if zone['field'] == 'ignore']
    words = []
    for word in page.get_text('words', sort=True):
        rect = fitz.Rect(word[:4]) * page.rotation_matrix
        if not any(rect.intersects(ignored) for ignored in ignores):
            words.append((rect, word[4], word[5:7]))
    values = {}
    for zone in zones:
        if zone['field'] == 'ignore':
            continue
        area = absolute(zone['rect'])
        lines = []
        last = None
        for rect, text, line in words:
            if not area.contains(rect):
                continue
            if line != last:
                lines.append([])
                last = line
            lines[-1].append(text)
        values[zone['field']] = '\n'.join(' '.join(line) for line in lines)
    return values
