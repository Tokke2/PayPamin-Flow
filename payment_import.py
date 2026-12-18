"""Conservative payment-PDF intake and human-confirmed layout recognition.

This module only reads records. It never changes invoice/payment balances.
A foreign reference excludes one explicitly mapped record, never a whole PDF.
"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from datetime import date

from payment_templates import preview_page, validate_layout
from i18n import _


def reference_kind(value):
    text = str(value or '').strip()
    # All two-digit years, not tied to the current calendar year. Never strip
    # arbitrary letters to turn an unknown reference into a Fortnox number.
    if re.fullmatch(r'(?:C|IF)[0-9]{2}(?:[- /]?[0-9]+)?', text, flags=re.IGNORECASE):
        return 'ignored'
    if re.fullmatch(r'[0-9]+', text):
        return 'fortnox'
    return 'review'


def readable_amount(value):
    """A single positive amount, not a label, subtotal list or refund."""
    text=str(value or '').strip()
    if not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+)(?:[,.][0-9]{2})?(?:[ \u00a0]+(?:SEK|EUR|USD|NOK|DKK|GBP|kr))?',text,re.IGNORECASE):
        return False
    number=re.sub(r'[A-Za-z \u00a0\u202f]','',text).replace(',','.')
    return Decimal(number)>0


def readable_date(value):
    """Require one valid ISO payment date, never silently accept a missing date."""
    text=str(value or '').strip()
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False  # invalid user data is a review result, not a runtime fault
    return True


def read_document(document, layout):
    layout = validate_layout(layout)
    keys = sorted({(zone['page'],zone.get('record',0)) for zone in layout['zones'] if zone['field'] != 'ignore'})
    rows = []
    for page, record in keys:
        # Validate even ignored/missing pages through the common extractor.
        values = preview_page(document, layout, page, record)
        if page in layout['ignored_pages']:
            continue
        status = ('skipped' if values.get('skip','').strip() else 'review') if 'skip' in values else reference_kind(values.get('reference',''))
        if status == 'fortnox' and (not readable_amount(values.get('amount','')) or not readable_date(values.get('date',''))):
            status = 'review'
        rows.append({'page':page,'record':record,'values':values,'status':status})
    return rows


def ready_to_reuse(rows):
    return bool(rows) and all(row['status'] != 'review' for row in rows)


def document_signature(document, layout):
    """Hash static words + geometry outside all variable/ignored rectangles.

    No filename, dynamic reference, amount or payer is stored as recognition
    evidence. Unmapped changing text causes review instead of a fuzzy guess.
    Page count, rotation, positions and labels must match a confirmed example.
    """
    import fitz
    layout = validate_layout(layout)
    data = [len(document)]
    for index in range(len(document)):
        page = document[index]
        if index in layout['ignored_pages']:
            data.append([index,'ignored']); continue
        areas = [fitz.Rect(z['rect'][0]*page.rect.width,z['rect'][1]*page.rect.height,
                           z['rect'][2]*page.rect.width,z['rect'][3]*page.rect.height)
                 for z in layout['zones'] if z['page'] == index and z['field']!='skip']
        skipped = [fitz.Rect(z['rect'][0]*page.rect.width,z['rect'][1]*page.rect.height,
                             z['rect'][2]*page.rect.width,z['rect'][3]*page.rect.height)
                   for z in layout['zones'] if z['page']==index and z['field']=='skip']
        words = []
        for word in page.get_text('words', sort=True):
            rect = fitz.Rect(word[:4])*page.rotation_matrix
            if any(rect.intersects(area) for area in areas) and not any(rect.intersects(area) for area in skipped):
                continue
            words.append([word[4],*[round(v,2) for v in rect]])
        # An active page needs stable text outside the marked values.
        if any(z['page']==index and z['field']!='ignore' for z in layout['zones']) and len(words)<2:
            return None
        data.append([index,round(page.rect.width,2),round(page.rect.height,2),page.rotation,words])
    return hashlib.sha256(json.dumps(data,ensure_ascii=False,separators=(',',':')).encode('utf-8')).hexdigest()


def confirmed_reading(document, layout):
    """Validate before saving over any existing human-confirmed template."""
    rows=read_document(document,layout)
    if not ready_to_reuse(rows):
        raise ValueError(_('Markera en entydig referens, belopp och giltigt betalningsdatum för varje betalning. Oklara referenser måste rättas före inlärning.'))
    signature=document_signature(document,layout)
    if signature is None:
        raise ValueError(_('Det saknas fasta kännetecken utanför rutorna. Markera bara värdena, inte hela sidan.'))
    return rows,signature


def import_payment_pdf(path, store, review):
    """Use a uniquely confirmed template, otherwise open human review.

    review(path) returns drafts for invoice selection, confirmed rows from an
    advanced editor, or None on cancel. Returning rows never trains anything.
    """
    from payment_watch import is_payment_filename
    if not is_payment_filename(path):
        return []
    import fitz
    with fitz.open(path) as document:
        if document.needs_pass or not document.is_pdf or not len(document):
            # Let the editor explain/handle unreadable documents; never accept.
            match = None
        else:
            match = store.match(document)
    if match is not None:
        from copy import deepcopy
        layout=store.load(match[0])[1]
        for row in match[1]:
            row['learned_reading']=True
            row['reading_zones']=deepcopy([zone for zone in layout['zones'] if zone['page']==row['page'] and zone.get('record',0)==row.get('record',0) and zone['field']!='ignore'])
        return match[1]
    return review(path)
