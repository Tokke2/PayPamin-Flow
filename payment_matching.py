"""Company-local, explicitly confirmed bank-payment allocation.

PDF parsing and template learning never book payments. Only apply() does,
inside a transaction with persistent duplicate and stale-invoice checks.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import sqlite3
import logging

logger=logging.getLogger(__name__)

from i18n import _
from payment_import import readable_amount, readable_date, reference_kind


class PaymentMatchError(ValueError):
    """A payment requires correction/review rather than an unsafe write."""


def cents(value):
    try:
        number=Decimal(str(value))
        if not number.is_finite() or number != number.quantize(Decimal('.01')):
            raise InvalidOperation
        return int(number*100)
    except (InvalidOperation,ValueError,TypeError) as exc:
        raise PaymentMatchError(_('Ogiltigt betalbelopp.')) from exc


def payment_values(row):
    values=row.get('values',{})
    reference=str(values.get('reference','')).strip()
    raw=str(values.get('amount','')).strip()
    day=str(values.get('date','')).strip()
    if row.get('status')!='fortnox' or reference_kind(reference)!='fortnox' or not readable_amount(raw) or not readable_date(day):
        raise PaymentMatchError(_('Kontrollera vald faktura, inbetalt belopp och betalningsdatum från bankunderlaget.'))
    suffix=re.search(r'(SEK|EUR|USD|NOK|DKK|GBP|kr)$',raw,re.I)
    unit=suffix.group().upper() if suffix else ''
    if unit=='KR':unit='SEK'
    currency=str(values.get('currency','')).strip().upper() or unit or 'SEK'
    if currency=='KR':currency='SEK'
    if not re.fullmatch('[A-Z]{3}',currency) or (unit and unit!=currency):
        raise PaymentMatchError(_('Betalningens valuta är oklar.'))
    amount=cents(re.sub(r'[A-Za-z \u00a0\u202f]','',raw).replace(',','.'))
    result=dict(reference=reference,amount=amount,date=day,currency=currency,
                transaction_id=str(values.get('transaction_id','')).strip(),
                recipient=str(values.get('recipient','')).strip())
    # Without a bank ID two identical payments cannot safely be distinguished.
    # Conservatively block a second allocation and ask for a mapped bank ID.
    evidence=([result['transaction_id'],result['recipient']] if result['transaction_id'] else
              [reference,amount,day,currency,result['recipient']])
    result['key']=hashlib.sha256(json.dumps(evidence,ensure_ascii=False).encode()).hexdigest()
    return result


STATE=('id','invoice_no','customer','amount','paid','currency','ignored','reviewed')


def invoice_state(invoice):
    return {key:invoice[key] for key in STATE}


class PaymentMatcher:
    def __init__(self,connect):
        self.connect=connect
        with connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS bank_payment_allocations (
                payment_key TEXT PRIMARY KEY, source_digest TEXT NOT NULL,
                page INTEGER NOT NULL, record INTEGER NOT NULL,
                invoice_id INTEGER NOT NULL, reference TEXT NOT NULL,
                amount_cents INTEGER NOT NULL, currency TEXT NOT NULL,
                payment_date TEXT NOT NULL, previous_paid REAL NOT NULL,
                new_paid REAL NOT NULL, created TEXT NOT NULL,
                UNIQUE(source_digest,page,record))''')

    def existing(self,row,digest):
        with self.connect() as db:
            db.row_factory=sqlite3.Row
            select='SELECT a.*,i.invoice_no AS matched_invoice_no FROM bank_payment_allocations a LEFT JOIN invoices i ON i.id=a.invoice_id '
            found=db.execute(select+'WHERE a.source_digest=? AND a.page=? AND a.record=?',
                             (digest,row['page'],row.get('record',0))).fetchone()
            if found is None and row.get('status')=='fortnox':
                payment=payment_values(row)
                found=db.execute(select+'WHERE a.payment_key=?',(payment['key'],)).fetchone()
        return dict(found) if found else None

    def candidates(self,row,search=''):
        reference=str(row.get('values',{}).get('reference','')).strip()
        with self.connect() as db:
            db.row_factory=sqlite3.Row
            if search.strip():
                # Literal substring search, not user-controlled SQL wildcards.
                rows=db.execute('''SELECT * FROM invoices WHERE ignored=0 AND
                    (instr(lower(invoice_no),lower(?))>0 OR instr(lower(customer),lower(?))>0)
                    ORDER BY invoice_no,id LIMIT 200''',(search.strip(),search.strip())).fetchall()
            elif reference_kind(reference)=='fortnox':
                rows=db.execute('SELECT * FROM invoices WHERE trim(invoice_no)=? ORDER BY id',
                                (reference,)).fetchall()
            else:
                rows=db.execute('SELECT * FROM invoices WHERE ignored=0 AND reviewed=1 ORDER BY invoice_no,id LIMIT 200').fetchall()
        return [dict(r) for r in rows]

    def apply(self,row,digest,expected,*,allow_different_reference=False,link_already_paid=False):
        payment=payment_values(row)
        if not re.fullmatch('[0-9a-f]{64}',digest):
            raise PaymentMatchError(_('Betalningsunderlagets kontrollsumma saknas.'))
        with self.connect() as db:
            db.row_factory=sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            found=db.execute('''SELECT 1 FROM bank_payment_allocations WHERE payment_key=? OR
                (source_digest=? AND page=? AND record=?)''',
                (payment['key'],digest,row['page'],row.get('record',0))).fetchone()
            if found:
                raise PaymentMatchError(_('Betalningen är redan registrerad. Samma betalning får inte bokas igen.'))
            current=db.execute('SELECT * FROM invoices WHERE id=?',(expected['id'],)).fetchone()
            if current is None or invoice_state(current)!=expected:
                raise PaymentMatchError(_('Fakturan har ändrats. Stäng dialogen och kontrollera matchningen igen.'))
            if current['ignored'] or not current['reviewed']:
                raise PaymentMatchError(_('Granska fakturan och ta bort eventuell ignorering innan betalningen kopplas.'))
            if str(current['invoice_no']).strip()!=payment['reference'] and not allow_different_reference:
                raise PaymentMatchError(_('Fakturanumret avviker. Ett uttryckligt val av annan faktura krävs.'))
            if str(current['currency']).strip().upper()!=payment['currency']:
                raise PaymentMatchError(_('Olika valutor kan inte kopplas utan valutahantering.'))
            amount=cents(current['amount']);previous=cents(current['paid'])
            remaining=amount-previous
            already_paid=remaining==0 and previous>0
            if (remaining<=0 and not (already_paid and link_already_paid)) or previous<0:
                raise PaymentMatchError(_('Fakturan är redan betald eller har ett ogiltigt saldo.'))
            if payment['amount']>(amount if already_paid else remaining):
                raise PaymentMatchError(_('Betalningen överstiger kvarvarande saldo. Överbetalningen måste hanteras separat.'))
            new_paid=previous if already_paid else previous+payment['amount']
            now=datetime.now().isoformat(timespec='seconds')
            if already_paid:
                logger.info('Confirmed evidence link to already-paid invoice; balance unchanged')
            elif new_paid==amount:
                db.execute("UPDATE invoices SET paid_before_marking=paid,paid_marked_at=?,paid_marked_source='bank',paid=? WHERE id=?",
                           (now,new_paid/100,current['id']))
            else:
                db.execute("UPDATE invoices SET paid=?,paid_before_marking=NULL,paid_marked_at='',paid_marked_source='' WHERE id=?",
                           (new_paid/100,current['id']))
            db.execute('INSERT INTO bank_payment_allocations VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                       (payment['key'],digest,row['page'],row.get('record',0),current['id'],
                        payment['reference'],payment['amount'],payment['currency'],payment['date'],previous/100,new_paid/100,now))
        return dict(invoice_id=current['id'],invoice_no=current['invoice_no'],paid=new_paid/100,
                    remaining=(amount-new_paid)/100,fully_paid=new_paid==amount,already_paid=already_paid)
