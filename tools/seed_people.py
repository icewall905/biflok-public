#!/usr/bin/env python3
"""Import legacy person keys after migrating and verifying the database backup."""

import asyncio
import os
from pathlib import Path
import sys

from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from biflok.config import Settings
from biflok.db import database_url
from biflok.env_aliases import resolve_setting
from biflok.people_import import import_people
from biflok.routing.catalog import Catalog


async def main():
    settings = Settings.from_env()
    seed = resolve_setting(os.environ, "ROUTING_SEED")
    catalog = Catalog(Path(seed) if seed else None)
    engine = create_async_engine(database_url(), hide_parameters=True)
    try:
        count = await import_people(engine, catalog.people, settings.tool_adults)
        print(f"{count} eligible person profiles reconciled")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
