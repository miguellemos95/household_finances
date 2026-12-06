import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.database import create_database_engine, create_session_factory
from app.errors import register_error_handlers
from app.ledger_router import router as ledger_router
from app.ledger_service import materialize_monthly_occurrences


LOGGER = logging.getLogger(__name__)
SCHEDULER_INTERVAL_SECONDS = 24 * 60 * 60


def materialize_for_app(app: FastAPI) -> int:
    from datetime import date

    with app.state.session_factory() as session:
        return materialize_monthly_occurrences(session, date.today())


async def run_occurrence_scheduler(app: FastAPI) -> None:
    while True:
        try:
            await asyncio.to_thread(materialize_for_app, app)
        except SQLAlchemyError:
            LOGGER.exception("Scheduled bill occurrence materialization failed.")
        await asyncio.sleep(SCHEDULER_INTERVAL_SECONDS)


@asynccontextmanager
async def application_lifespan(app: FastAPI):
    try:
        await asyncio.to_thread(materialize_for_app, app)
    except SQLAlchemyError:
        LOGGER.exception("Initial bill occurrence materialization failed.")
    task = asyncio.create_task(run_occurrence_scheduler(app))
    app.state.occurrence_scheduler_task = task
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(
        title="Household Finances API",
        version="0.1.0",
        lifespan=application_lifespan,
    )
    app.state.database_engine = engine or create_database_engine(settings.database_url)
    app.state.session_factory = create_session_factory(app.state.database_engine)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_origin],
        allow_methods=["GET", "POST", "PATCH", "PUT"],
        allow_headers=["*"],
    )
    register_error_handlers(app)
    app.include_router(ledger_router)

    @app.get("/health/live", tags=["health"])
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", tags=["health"])
    def ready(request: Request) -> dict[str, str]:
        with request.app.state.database_engine.connect() as connection:
            connection.execute(text("SELECT 1"))

        return {"status": "ready", "database": "ok"}

    return app


app = create_app()
