"""Read-only payment suggestions and learning from approved invoice links.

Unrecognized fields stay blank. No invoice balance/date is substituted for bank
values. Only uniquely located PDF evidence can become a confirmed template.
"""
from __future__ import annotations

import hashlib
import json

from payment_import import readable_amount, readable_date, reference_kind, confirmed_reading
from payment_templates import validate_layout

OPTIONAL_FIELDS=('payer','recipient','transaction_id','currency')

LABELS={
    'payer':(('betalare',),('avsändare',),('kund',),('payer',)),
    'amount':(('belopp',),('inbetalt','belopp'),('amount',)),
    'date':(('datum',),('betalningsdatum',),('bokföringsdatum',),('date',)),
    'reference':(('referens',),('betalningsreferens',),('meddelande',),('reference',)),
    'recipient':(('mottagare',),('mottagarkonto',),('recipient',),('account',)),
    'transaction_id':(('transaktions-id',),('transaktionsid',),('transaction','id'),('transaction-id',)),
    'currency':(('valuta',),('currency',)),
}


def _lines(page):
    """Horizontal text-layer lines only; rotated/image pages require review."""
    import fitz
    if page.rotation:return []
    lines=[]
    for word in page.get_text('words',sort=True):
        rect=fitz.Rect(word[:4])
        if not lines or abs(lines[-1][0][1]-rect.y0)>2:
            lines.append([])
        lines[-1].append((*rect,word[4]))
    return [sorted(line,key=lambda w:w[0]) for line in lines]


def _fields(page):
    result={field:[] for field in LABELS}
    for line in _lines(page):
        text=[w[4].lower().rstrip(':') for w in line]
        for field,labels in LABELS.items():
            for label in labels:
                if tuple(text[:len(label)])==label:
                    values=[w for w in line[len(label):] if w[4] not in (':','-')]
                    result[field].append(values)
                    break
    return result


def _text(words):
    return ' '.join(w[4] for w in words)


def _record_fields(page):
    fields=_fields(page)
    anchors=fields['amount'] or fields['reference'] or [[]]
    baselines=[words[0][1] if words else page.rect.height/2 for words in anchors]
    result=[]
    for record in range(len(anchors)):
        lower=(baselines[record-1]+baselines[record])/2 if record else 0
        upper=(baselines[record]+baselines[record+1])/2 if record+1<len(anchors) else page.rect.height
        selected={key:[v for v in values if v and lower<=v[0][1]<upper] for key,values in fields.items()}
        if not selected['date'] and len(fields['date'])==1:selected['date']=fields['date']
        # A time printed after the unique labelled date is not part of the date.
        selected['date']=[[w for w in words if readable_date(w[4])] for words in selected['date']]
        result.append(selected)
    return result


def suggest_document(document):
    """One draft per labelled amount, or a blank draft for an unknown page.

    Labels and raw text propose values, not approval. Multiple reference/date
    alternatives remain blank. A shared date is used only when unique.
    """
    rows=[]
    for index,page in enumerate(document):
        for record,fields in enumerate(_record_fields(page)):
            refs=fields['reference'];dates=fields['date']
            words=fields['amount'][0] if len(fields['amount'])==1 else []
            reference=_text(refs[0]) if len(refs)==1 else ''
            day=_text(dates[0]) if len(dates)==1 else ''
            raw_amount=_text(words)
            status=reference_kind(reference)
            if status=='fortnox' and (not readable_amount(raw_amount) or not readable_date(day)):
                status='review'
            rows.append(dict(page=index,record=record,status=status,
                values=dict(reference=reference,amount=raw_amount,date=day,**{field:_text(fields[field][0]) for field in OPTIONAL_FIELDS if len(fields[field])==1 and _text(fields[field][0]).strip()}),simple_review=True))
    return rows


def suggest_pdf(path):
    import fitz
    with fitz.open(path) as document:
        if document.needs_pass or not document.is_pdf or not len(document):
            from i18n import _
            raise ValueError(_('Välj en olåst PDF med minst en sida.'))
        return suggest_document(document)


def _rect(page,words):
    import fitz
    area=fitz.Rect(words[0][:4])
    for word in words[1:]:area|=fitz.Rect(word[:4])
    # Use the whole selected words, with a small tolerance and page bounds.
    area=(area+(-.5,-.5,.5,.5)) & page.rect
    return [area.x0/page.rect.width,area.y0/page.rect.height,area.x1/page.rect.width,area.y1/page.rect.height]


def _learned_rect(page,words):
    """Learn the labelled value's row, not the old string's character count.

    Extend right only if these are the last words on that horizontal line.
    A selected invoice token before a customer number must stay narrow.
    Manual rectangles are never widened.
    """
    area=_rect(page,words)
    right=max(word[2] for word in words)
    bottom=max(word[3] for word in words);top=min(word[1] for word in words)
    same_line=[word for line in _lines(page) for word in line if word[1]<bottom and word[3]>top]
    if same_line and right>=max(word[2] for word in same_line)-.1:
        # Use the stable label boundary too: right-aligned amounts/numbers
        # grow to the left. Keeping the old value's x0 could miss leading words.
        left=min(word[0] for word in words)
        preceding=[word[2] for word in same_line if word[2]<left-.1]
        if preceding:area[0]=min(area[0],(max(preceding)+.5)/page.rect.width)
        area[2]=1.0
    return area


def _same_text(first,second):
    return ' '.join(str(first or '').split())==' '.join(str(second or '').split())


def learn_confirmed_matches(store,path,rows):
    """Called only after *all* document records have explicit allocations.

    No learning for absent/ambiguous field locations or manual number overrides.
    A learned template reads every record and retains exact static evidence;
    altered layout/static text or multiple possible templates still asks again.
    """
    import fitz
    from payment_matching import payment_values
    with fitz.open(path) as document:
        drafts=suggest_document(document)
        if len(drafts)!=len(rows) or {(r['page'],r['record']) for r in drafts}!={(r['page'],r['record']) for r in rows}:
            return False
        zones=[]
        for row in rows:
            if row.get('manual_invoice_override'):return False
            if row.get('status')=='skipped':
                marked=validate_layout(dict(format=1,zones=row.get('reading_zones',[]),ignored_pages=[]))['zones']
                skips=[z for z in marked if z['field']=='skip' and z['page']==row['page'] and z.get('record',0)==row.get('record',0)]
                if not skips:return False
                zones.extend(skips);continue
            page=document[row['page']]
            records=_record_fields(page)
            if row.get('record',0)>=len(records):return False
            fields=records[row.get('record',0)]
            reference=str(row['values'].get('reference','')).strip()
            if reference_kind(reference)!=('ignored' if row['status']=='ignored' else 'fortnox'):return False
            marked=validate_layout(dict(format=1,zones=row.get('reading_zones',[]),ignored_pages=[]))['zones']
            if any(z['page']!=row['page'] or z.get('record',0)!=row.get('record',0) or z['field'] not in ('reference','amount','date')+OPTIONAL_FIELDS for z in marked):return False
            selected={z['field']:z for z in marked}
            if any(field in selected and not str(row['values'].get(field,'')).strip() for field in OPTIONAL_FIELDS):return False
            fields_to_learn=('reference','amount','date')+tuple(field for field in OPTIONAL_FIELDS if str(row['values'].get(field,'')).strip() or field in selected)
            for field in fields_to_learn:
                if field in selected:
                    zones.append(selected[field]);continue
                if page.rotation:return False  # unmarked rotated fields need review
                if field=='reference':
                    choices=[[w for w in words if w[4]==reference] for words in fields['reference']]
                    if any(len(words)>1 for words in choices):return False
                    choices=[words for words in choices if words]
                elif field=='date':
                    choices=[words for words in fields['date'] if _text(words)==row['values'].get('date','') and readable_date(_text(words))]
                elif field in OPTIONAL_FIELDS:
                    choices=[words for words in fields[field] if _same_text(_text(words),row['values'].get(field,''))]
                    if field=='currency' and not choices and not fields['currency']:
                        # A currency printed with the amount is bank evidence too.
                        normalize=lambda text: 'SEK' if str(text).strip().upper()=='KR' else str(text).strip().upper()
                        choices=[[word] for words in fields['amount'] for word in words if normalize(word[4])==normalize(row['values'].get(field,''))]
                else:
                    choices=[]
                    for words in fields['amount']:
                        candidate=dict(row,values=dict(row['values'],amount=_text(words)),status='fortnox')
                        if row['status']=='ignored':
                            if _text(words)==row['values'].get('amount',''):choices.append(words)
                        elif readable_amount(_text(words)):
                            if payment_values(candidate)['amount']==payment_values(row)['amount'] and payment_values(candidate)['currency']==payment_values(row)['currency']:
                                choices.append(words)
                if len(choices)!=1:return False
                zones.append(dict(page=row['page'],record=row.get('record',0),field=field,rect=_learned_rect(page,choices[0])))
        layout=validate_layout(dict(format=1,zones=zones,ignored_pages=[]))
        from payment_import import read_document, ready_to_reuse, document_signature
        extracted=read_document(document,layout)
        if not ready_to_reuse(extracted) or document_signature(document,layout) is None:return False
        # Prove the layout reads the approved references/dates and monetary values.
        for actual,approved in zip(extracted,sorted(rows,key=lambda r:(r['page'],r.get('record',0)))):
            if actual['status']=='skipped' and approved['status']=='skipped':continue
            if actual['values'].get('reference')!=approved['values'].get('reference') or actual['values']['date']!=approved['values']['date']:
                return False
            if any(not _same_text(actual['values'].get(field,''),approved['values'].get(field,'')) for field in OPTIONAL_FIELDS if field!='currency'):return False
            normalize_currency=lambda text:'SEK' if str(text or '').strip().upper()=='KR' else str(text or '').strip().upper()
            if normalize_currency(actual['values'].get('currency'))!=normalize_currency(approved['values'].get('currency')):return False
            if actual['status']!=approved['status']:return False
            if actual['status']=='fortnox' and (payment_values(actual)['amount']!=payment_values(approved)['amount'] or payment_values(actual)['currency']!=payment_values(approved)['currency']):return False
        key=hashlib.sha256(json.dumps(layout,sort_keys=True).encode()).hexdigest()
        name='Inlärd betalningslayout '+key[:12]
        identity=next((i for i,n in store.list() if n==name),None)
        if identity is not None:
            if store.load(identity)[1]!=layout:return False
        else:
            identity=store.save(None,name,layout)
        store.learn(identity,document)
        return True
