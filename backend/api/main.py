"""FastAPI application entry point."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.agents import event_chain
from backend.api.routes import (
    admin,
    auth,
    beds,
    dashboard,
    district,
    harness,
    health,
    impact,
    integrations,
    opd,
    plans,
    reports,
    scribe,
    staffing,
    ward,
)
from backend.harness import trace as harness_trace
from backend.models import Base
from backend.services import accounts, opd_chat
from backend.services import reports as reports_service
from backend.services.config import get_settings
from backend.services.database import SessionLocal, engine
from backend.services.event_bus import event_bus
from backend.services.live_feed import live_feed


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Create the initial schema for the local MVP and start the live feed."""
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        accounts.ensure_dummy_accounts(db)  # only when DUMMY_ACCOUNTS_ENABLED=true (never in production)
    harness_trace.configure_sink(SessionLocal)
    await event_chain.install(event_bus, SessionLocal)
    live_feed.start(SessionLocal)
    notifier = asyncio.create_task(opd_chat.notifier_loop(SessionLocal))
    nightly = asyncio.create_task(reports_service.nightly_loop(SessionLocal))
    yield
    notifier.cancel()
    nightly.cancel()
    await live_feed.stop()
    harness_trace.flush()
    harness_trace.configure_sink(None)


app = FastAPI(
    title="FlowPilot API",
    description="Human-approved hospital operations copilot. Synthetic data only.",
    version="0.1.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_origin_regex=get_settings().cors_origin_regex or None,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(health.router, prefix="/api/v1")
app.include_router(auth.router, prefix="/api/v1")
app.include_router(beds.router, prefix="/api/v1")
app.include_router(beds.hospitals_router, prefix="/api/v1")
app.include_router(plans.router, prefix="/api/v1")
app.include_router(plans.copilot_router, prefix="/api/v1")
app.include_router(plans.notifications_router, prefix="/api/v1")
app.include_router(scribe.router, prefix="/api/v1")
app.include_router(opd.router, prefix="/api/v1")
app.include_router(ward.discharge_router, prefix="/api/v1")
app.include_router(ward.handover_router, prefix="/api/v1")
app.include_router(staffing.router, prefix="/api/v1")
app.include_router(reports.router, prefix="/api/v1")
app.include_router(district.command_router, prefix="/api/v1")
app.include_router(district.district_router, prefix="/api/v1")
app.include_router(impact.impact_router, prefix="/api/v1")
app.include_router(impact.demo_router, prefix="/api/v1")
app.include_router(harness.router, prefix="/api/v1")
app.include_router(admin.router, prefix="/api/v1")
app.include_router(dashboard.router, prefix="/api/v1")
app.include_router(integrations.public_router, prefix="/api/v1")
app.include_router(integrations.facilities_router, prefix="/api/v1")
app.include_router(integrations.admin_router, prefix="/api/v1")
