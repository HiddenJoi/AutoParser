"""Sync independent sources without sharing credentials or aborting other imports."""
import asyncio
import logging
import os

import httpx

from .file_sources import refresh_files
from .model import SourceError, now_moscow
from .pad import refresh_programme, refresh_timetable
from .smartlms import Credentials, LoginError, SmartLMS
from .study_data import SMART
from .wiki_reference import refresh_references

LOG = logging.getLogger(__name__)


def enabled(name, default='1'):
    setting = os.getenv(name, default).strip()
    if setting not in ('0', '1'):
        raise SourceError(f'{name} должен быть 0 или 1')
    return setting == '1'


class StudySync:
    def __init__(self, database, sources, owner, client, *, credentials=None, lms_factory=SmartLMS):
        self.database, self.sources, self.owner, self.client = database, sources, owner, client
        self.library = database.study
        self.credentials, self.lms_factory = credentials, lms_factory
        self.lms = None
        self.locked = False
        self.library.bind(owner, credentials.account if owner and credentials else None)

    @classmethod
    def configured(cls, sync):
        login = Credentials.configured() if enabled('HSE_ENABLED') and sync.owner_id else None
        return cls(sync.database, sync.sources, sync.owner_id, sync.client, credentials=login)

    def group(self):
        user = self.database.user(self.owner) if self.owner else None
        return user['audience'] if user else None

    async def close(self):
        if self.lms:
            await self.lms.__aexit__(None, None, None)
            self.lms = None

    async def refresh_lms(self):
        if not self.owner or not self.credentials or self.locked:
            return
        old = self.library.snapshot(SMART, self.owner)
        try:
            if self.lms is None:
                self.lms = await self.lms_factory(self.credentials).__aenter__()
                await self.lms.login()
            snapshot = await self.lms.snapshot(now_moscow(), (old or {}).get('body'))
            self.library.save_lms(self.owner, self.credentials.account, snapshot)
            return
        except LoginError as exc:
            self.locked = True
            self.library.bind(None, None)
            message = str(exc)
        except (ValueError, TypeError, LookupError, httpx.HTTPError, httpx.InvalidURL, OSError):
            message = 'Не удалось получить данные SmartLMS'
        await self.close()
        self.library.fail(SMART, message, self.owner)
        LOG.warning('%s', message)

    async def refresh_public(self, files=True):
        await asyncio.gather(refresh_references(self.database, self.sources, self.client),
                             refresh_programme(self.library, self.client))
        if files:
            async with httpx.AsyncClient(timeout=30) as client:
                return await refresh_files(self.library, client, group=self.group())

    async def refresh_schedule(self, groups=()):
        group = self.group()
        await refresh_timetable(self.library, self.client, groups or ([group] if group else []),
                                now_moscow().date())

    async def once(self, groups=(), files=True):
        try:
            await asyncio.gather(self.refresh_lms(), self.refresh_schedule(groups), self.refresh_public(files))
        finally:
            await self.close()

    async def run(self):
        files = enabled('HSE_INDEX_FILES')

        async def repeat(operation, interval, *args):
            while True:
                try:
                    await operation(*args)
                except Exception as exc:
                    # Do not log request URLs, session identifiers or document share keys.
                    LOG.warning('Ошибка обновления %s (%s)', operation.__name__, type(exc).__name__)
                await asyncio.sleep(interval)
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(repeat(self.refresh_lms, 30 * 60))
                tasks.create_task(repeat(self.refresh_schedule, 30 * 60))
                tasks.create_task(repeat(self.refresh_public, 6 * 60 * 60, files))
        finally:
            await self.close()
