"""Explicit, reversible whole-file exclusions scoped to the active company.

A rule matches every selected text region (AND), page geometry and page count.
It never uses filenames or fuzzy matching and never writes invoice balances.
"""
import hashlib
import json
import re
from datetime import datetime, timezone

from i18n import _
from payment_templates import preview_page, validate_layout


def normalized(text):
    return ' '.join(text.split()).casefold()


def selected_text(document, zone):
    mapped=dict(zone,field='reference',record=0)
    validate_layout(dict(format=1,zones=[mapped],ignored_pages=[]))
    return preview_page(document,dict(format=1,zones=[mapped],ignored_pages=[]),zone['page'])['reference']


def make_rule(document,zones):
    if not zones or len(zones)>8:
        raise ValueError(_('Markera en till åtta textrutor som kännetecknar filer att ignorera.'))
    selections=[]
    for zone in zones:
        text=normalized(selected_text(document,zone))
        if len(text)<8 or len(text.split())<2 or not any(c.isalpha() for c in text):
            raise ValueError(_('Varje ruta måste innehålla minst två ord och åtta tecken. Välj tydliga kännetecken, inte bara ett belopp.'))
        selections.append(dict(page=zone['page'],rect=zone['rect'],text=text))
    return dict(format=1,pages=[[round(p.rect.width,2),round(p.rect.height,2),p.rotation] for p in document],selections=selections)


def matches(document,rule):
    geometry=[[round(p.rect.width,2),round(p.rect.height,2),p.rotation] for p in document]
    if rule.get('format')!=1 or rule.get('pages')!=geometry or not rule.get('selections'):return False
    return all(normalized(selected_text(document,zone))==zone['text'] for zone in rule['selections'])


class FileRuleStore:
    def __init__(self,connect):
        self.connect=connect
        with connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS payment_file_rules (id TEXT PRIMARY KEY,payload TEXT NOT NULL,active INTEGER NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS payment_ignored_files (digest TEXT PRIMARY KEY,name TEXT NOT NULL,rule_id TEXT NOT NULL,created TEXT NOT NULL,active INTEGER NOT NULL)')

    def ignored(self,digest):
        with self.connect() as db:
            return db.execute('SELECT 1 FROM payment_ignored_files WHERE digest=? AND active=1',(digest,)).fetchone() is not None

    def match_file(self,path):
        with self.connect() as db:
            rules=db.execute('SELECT id,payload FROM payment_file_rules WHERE active=1 ORDER BY id').fetchall()
        if not rules:return None  # Don't open/parse a PDF without any active rules.
        import fitz
        with fitz.open(path) as document:
            if document.needs_pass or not document.is_pdf:return None
            for identity,payload in rules:
                if matches(document,json.loads(payload)):return identity
        return None

    def ignore(self,digest,name,*,rule=None,rule_id=''):
        if not re.fullmatch('[0-9a-f]{64}',digest):raise ValueError('Invalid file digest')
        payload=json.dumps(rule,ensure_ascii=False,sort_keys=True,allow_nan=False) if rule else None
        if payload:rule_id=hashlib.sha256(payload.encode()).hexdigest()
        with self.connect() as db:
            if payload:
                db.execute('INSERT OR REPLACE INTO payment_file_rules VALUES(?,?,1)',(rule_id,payload))
            elif rule_id and not db.execute('SELECT 1 FROM payment_file_rules WHERE id=? AND active=1',(rule_id,)).fetchone():
                raise ValueError('Inactive file rule')
            db.execute('INSERT OR REPLACE INTO payment_ignored_files VALUES(?,?,?,?,1)',
                       (digest,name,rule_id,datetime.now(timezone.utc).isoformat()))
        return rule_id

    def entries(self):
        with self.connect() as db:
            files=[('file',r[0],r[1]) for r in db.execute('SELECT digest,name FROM payment_ignored_files WHERE active=1 ORDER BY created')]
            rules=[('rule',r[0],' / '.join(z['text'] for z in json.loads(r[1])['selections']))
                   for r in db.execute('SELECT id,payload FROM payment_file_rules WHERE active=1 ORDER BY id')]
        return files+rules

    def restore(self,kind,identity):
        with self.connect() as db:
            if kind=='file':
                # To re-read a rule-matched file the rule must also be disabled;
                # otherwise the very next scan would exclude it again.
                found=db.execute('SELECT rule_id FROM payment_ignored_files WHERE digest=?',(identity,)).fetchone()
                rule_id=found[0] if found else ''
                db.execute('UPDATE payment_ignored_files SET active=0 WHERE digest=?',(identity,))
            elif kind=='rule':rule_id=identity
            else:raise ValueError('Unknown exclusion type')
            if rule_id:
                db.execute('UPDATE payment_file_rules SET active=0 WHERE id=?',(rule_id,))
                db.execute('UPDATE payment_ignored_files SET active=0 WHERE rule_id=?',(rule_id,))
