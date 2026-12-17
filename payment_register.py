"""Company-local processed-document registry with an atomic JSON mirror.

SQLite remains authoritative for allocation transactions. The JSON database
contains processed hashes, links and pending drafts, never the PDF bytes.
"""
from pathlib import Path
import json
import os
import sqlite3
import tempfile


class PaymentRegister:
    def __init__(self,connect,path):
        self.connect,self.path=connect,Path(path)
        from payment_file_rules import FileRuleStore
        FileRuleStore(connect)
        with connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS payment_documents (digest TEXT PRIMARY KEY, completed TEXT NOT NULL,payload TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS payment_drafts (digest TEXT NOT NULL,page INTEGER NOT NULL,record INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(digest,page,record))')

    def complete(self,digest):
        with self.connect() as db:
            return db.execute('SELECT 1 FROM payment_documents WHERE digest=?',(digest,)).fetchone() is not None

    def finish(self,digest,rows):
        from datetime import datetime,timezone
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO payment_documents VALUES(?,?,?)',(digest,datetime.now(timezone.utc).isoformat(),json.dumps(rows,ensure_ascii=False,allow_nan=False)))
            db.execute('DELETE FROM payment_drafts WHERE digest=?',(digest,))

    def draft(self,digest,row=None,page=0,record=0):
        with self.connect() as db:
            if row is not None:
                db.execute('INSERT OR REPLACE INTO payment_drafts VALUES(?,?,?,?)',
                           (digest,row['page'],row.get('record',0),json.dumps(row,ensure_ascii=False,allow_nan=False)))
                return row
            found=db.execute('SELECT payload FROM payment_drafts WHERE digest=? AND page=? AND record=?',(digest,page,record)).fetchone()
        return json.loads(found[0]) if found else None

    def save_rows(self,digest,rows):
        """Cache the entire extraction atomically, never a truncated document."""
        payloads=[(digest,row['page'],row.get('record',0),json.dumps(row,ensure_ascii=False,allow_nan=False)) for row in rows]
        with self.connect() as db:
            db.execute('DELETE FROM payment_drafts WHERE digest=?',(digest,))
            db.executemany('INSERT INTO payment_drafts VALUES(?,?,?,?)',payloads)

    def rows(self,digest):
        with self.connect() as db:
            found=db.execute('SELECT payload FROM payment_drafts WHERE digest=? ORDER BY page,record',(digest,)).fetchall()
        return [json.loads(r[0]) for r in found] or None

    def sync(self):
        """Regenerate from DB; a failed mirror never rolls back booked money."""
        with self.connect() as db:
            db.row_factory=sqlite3.Row
            db.execute('BEGIN')
            documents=[dict(r) for r in db.execute('SELECT * FROM payment_documents ORDER BY digest')]
            drafts=[dict(r) for r in db.execute('SELECT * FROM payment_drafts ORDER BY digest,page,record')]
            links=[dict(r) for r in db.execute('SELECT * FROM bank_payment_allocations ORDER BY created,payment_key')]
            ignored=[dict(r) for r in db.execute('SELECT * FROM payment_ignored_files ORDER BY digest')]
            rules=[dict(r) for r in db.execute('SELECT * FROM payment_file_rules ORDER BY id')]
        for entry in documents+drafts+rules:entry['payload']=json.loads(entry['payload'])
        payload=dict(format=1,documents=documents,links=links,drafts=drafts,ignored_files=ignored,file_rules=rules)
        if self.path.is_symlink():raise ValueError('Payment JSON registry must not be a symbolic link')
        self.path.parent.mkdir(parents=True,exist_ok=True)
        fd,name=tempfile.mkstemp(prefix='.payment-register-',suffix='.json',dir=self.path.parent)
        temporary=Path(name)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as handle:
                json.dump(payload,handle,ensure_ascii=False,indent=2,allow_nan=False)
                handle.flush();os.fsync(handle.fileno())
            os.replace(temporary,self.path)
        finally:
            temporary.unlink(missing_ok=True)
