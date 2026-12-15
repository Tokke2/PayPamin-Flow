"""Local company isolation; existing installations remain the default company.

Only names/IDs and the last selected company live in the registry. Financial
records, settings and files stay in separate directories and SQLite databases.
A profile switch starts a fresh process; no live database globals are rebound.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from uuid import uuid4
from i18n import _

PROFILE_ENV = 'PAYPAMIN_COMPANY_PROFILE'
DEFAULT_ID = 'default'
DEFAULT_NAME = 'Befintligt företag'
_ID = re.compile(r'^[a-f0-9]{32}$')
logger = logging.getLogger('paypamin-flow')


class CompanyProfileError(ValueError):
    """Invalid metadata must never silently select a different company's data."""


@dataclass(frozen=True)
class CompanyProfile:
    id: str
    name: str


@dataclass(frozen=True)
class CompanyPaths:
    root: Path
    database: Path
    data: Path

    @property
    def import_dir(self):
        return self.data / 'import'

    @property
    def export_dir(self):
        return self.data / 'export'

    @property
    def svg_dir(self):
        return self.data / 'svg'


def _name(value):
    if not isinstance(value, str):
        raise CompanyProfileError(_("Ange ett företagsnamn."))
    name = unicodedata.normalize('NFKC', value).strip()
    if not name or len(name) > 100 or any(unicodedata.category(c).startswith('C') for c in name):
        raise CompanyProfileError(_("Företagsnamnet måste innehålla 1–100 synliga tecken."))
    return name


class CompanyRegistry:
    def __init__(self, app_dir):
        self.root = Path(app_dir)
        self.path = self.root / 'company-profiles.json'

    def read(self):
        if self.path.is_symlink():
            raise CompanyProfileError(_("Företagsregistret får inte vara en symbolisk länk."))
        try:
            state = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            logger.debug('No company registry yet; preserving the existing company')
            return {'format': 1, 'active': DEFAULT_ID, 'profiles': [{'id': DEFAULT_ID, 'name': DEFAULT_NAME}]}
        except (OSError, ValueError) as exc:
            raise CompanyProfileError(_('Företagsregistret kunde inte läsas: {error}', error=exc)) from exc
        if not isinstance(state, dict) or state.get('format') != 1 or not isinstance(state.get('profiles'), list):
            raise CompanyProfileError(_("Företagsregistret har ett ogiltigt format."))
        ids = set(); names = set()
        for profile in state['profiles']:
            if not isinstance(profile, dict):
                raise CompanyProfileError(_("Ogiltig företagsprofil."))
            identity = profile.get('id')
            if not isinstance(identity, str) or (identity != DEFAULT_ID and not _ID.fullmatch(identity)) or identity in ids:
                raise CompanyProfileError(_("Ogiltigt eller dubblerat företags-ID."))
            name = _name(profile.get('name'))
            if name.casefold() in names:
                raise CompanyProfileError(_("Dubblerat företagsnamn i registret."))
            ids.add(identity); names.add(name.casefold())
        if DEFAULT_ID not in ids or not isinstance(state.get('active'),str) or state['active'] not in ids:
            raise CompanyProfileError(_("Det första eller aktiva företaget saknas i registret."))
        return state

    def profiles(self):
        return tuple(CompanyProfile(p['id'], p['name']) for p in self.read()['profiles'])

    def current(self, explicit=None):
        state = self.read()
        identity = state['active'] if explicit is None else explicit
        for entry in state['profiles']:
            if entry['id'] == identity:
                return CompanyProfile(entry['id'], entry['name'])
        raise CompanyProfileError(_("Företaget finns inte. Ett annat företags data öppnas inte som ersättning."))

    def _write(self, state):
        self.root.mkdir(parents=True, exist_ok=True)
        descriptor, filename = tempfile.mkstemp(prefix='.company-profiles-', suffix='.json', dir=self.root)
        temporary = Path(filename)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
                json.dump(state, handle, ensure_ascii=False, indent=2)
                handle.flush(); os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.exception('Company metadata temporary-file cleanup failed')

    def create(self, name):
        state = self.read(); name = _name(name)
        if any(_name(p['name']).casefold() == name.casefold() for p in state['profiles']):
            raise CompanyProfileError(_("Ett företag med det namnet finns redan."))
        identity = uuid4().hex
        state['profiles'].append({'id': identity, 'name': name})
        # No settings, invoices or logos are copied from the current company.
        self._write(state)
        return CompanyProfile(identity, name)

    def rename(self, identity, name):
        state = self.read(); name = _name(name)
        self.current(identity)
        if any(p['id'] != identity and _name(p['name']).casefold() == name.casefold() for p in state['profiles']):
            raise CompanyProfileError(_("Ett företag med det namnet finns redan."))
        for profile in state['profiles']:
            if profile['id'] == identity:
                profile['name'] = name
        self._write(state)

    def activate(self, identity):
        state = self.read()
        self.current(identity)
        state['active'] = identity
        self._write(state)

    def paths(self, identity, app_folder, frozen=False):
        self.current(identity)
        if identity == DEFAULT_ID:
            return CompanyPaths(self.root, self.root / 'paminnelseapp.sqlite3', self.root if frozen else Path(app_folder))
        base = self.root / 'companies'
        root = base / identity
        if base.is_symlink() or root.is_symlink() or root.resolve().parent != base.resolve():
            raise CompanyProfileError(_("Företagsmappen ligger utanför sin tilldelade plats."))
        for name in ('paminnelseapp.sqlite3', 'import', 'export', 'svg', 'backups', 'reminder_journal.json'):
            if (root / name).is_symlink():
                raise CompanyProfileError(_("Företagsdata får inte länka till en annan mapp."))
        return CompanyPaths(root, root / 'paminnelseapp.sqlite3', root)


def switch_company(registry, identity, target_path, log_path):
    """Keep the old process/selection on failure; persist only a live UI handoff.

    The caller blocks imports, edits and updates for the duration, and exits the
    old process after success. Both processes use the same global instance lock.
    """
    from update_installer import (prepare_runtime_restart, restart_updated_app,
                                  wait_for_update_restart, stop_updated_app, cleanup_update)
    registry.current(identity)
    installed = prepare_runtime_restart(target_path, log_path)
    process = None
    try:
        process = restart_updated_app(installed, environment_overrides={PROFILE_ENV: identity})
        wait_for_update_restart(installed, process)
        registry.activate(identity)
    except Exception:
        logger.exception('Company switch failed; retaining the existing company')
        if process is not None:
            stop_updated_app(process)
        raise
    finally:
        try:
            cleanup_update(installed)
        except Exception:
            logger.exception('Company restart temporary-file cleanup failed')
