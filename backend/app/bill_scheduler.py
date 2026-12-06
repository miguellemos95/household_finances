import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, time, timedelta

from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from app.ledger_service import materialize_monthly_occurrences

LOGGER = logging.getLogger(__name__)


def _materialize(app: FastAPI) -> None:
    with app.state.session_factory() as session:
        materialize_monthly_occurrences(session, date.today())


async def _run_once(app: FastAPI) -> None:
    try:
        await asyncio.to_thread(_materialize, app)
    except SQLAlchemyError:
        LOGGER.exception("Bill occurrence materialization failed; the next run will retry.")


async def _run_periodically(app: FastAPI) -> None:
    while True:
        now = datetime.now()
        midnight = datetime.combine(now.date() + timedelta(days=1), time.min)
        await asyncio.sleep((midnight - now).total_seconds())
        await _run_once(app)


@asynccontextmanager
async def application_lifespan(app: FastAPI) -> AsyncIterator[None]:
    await _run_once(app)
    task = asyncio.create_task(_run_periodically(app))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
