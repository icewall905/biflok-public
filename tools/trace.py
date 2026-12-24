#!/usr/bin/env python3
"""Print a retained Biflok trace by numeric record ID or turn UUID."""

import argparse
import asyncio
import json
from pathlib import Path
import sys
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from biflok.db import database_url


async def show(identifier: str):
    engine = create_async_engine(database_url(), hide_parameters=True)
    try:
        by_id = identifier.isdecimal()
        value = int(identifier) if by_id else UUID(identifier)
        query = "SELECT * FROM turns WHERE id = :value" if by_id else (
            "SELECT * FROM turns WHERE turn_id = :value ORDER BY id DESC LIMIT 1"
        )
        async with engine.connect() as connection:
            trace = (await connection.execute(text(query), {"value": value})).mappings().first()
            if trace is None:
                raise SystemExit("Trace not found")
            print(json.dumps(dict(trace), indent=2, default=str, ensure_ascii=False))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("turn")
    asyncio.run(show(parser.parse_args().turn))
