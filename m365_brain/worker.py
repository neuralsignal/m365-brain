"""Sync worker — runs (user, extractor) jobs independently via a thread pool.

Separated from the Reflex admin UI. Communicates only through PostgreSQL:
reads users + preferences, writes ExtractorStatus rows.
Can run as a standalone process (`m365-brain worker`) or as a thread
within the Reflex app via `start_worker_thread()`.
"""

from __future__ import annotations

import hashlib
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import structlog
from sqlalchemy import Engine, text
from sqlmodel import Session, select

from m365_brain.config import Config, WorkerConfig
from m365_brain.config.errors import ConfigError
from m365_brain.m365.auth.token_provider import TokenRefreshError, TokenStoreProtocol, make_web_token_provider
from m365_brain.m365.client import GraphApiError
from m365_brain.m365.errors import AuthTransportError
from m365_brain.m365.extractors.errors import ExtractorError
from m365_brain.models import ExtractorPreference, ExtractorStatus, User
from m365_brain.state import JsonStateStore
from m365_brain.storage import create_user_storage
from m365_brain.sync import EXTRACTORS, run_extractors
from m365_brain.validation import validate_user_id

log = structlog.get_logger()


def _require_worker_config(config: Config) -> WorkerConfig:
    """Return the worker config, raising ConfigError if not configured.

    Reads every section a job reads too: a `${VAR}` unset in one raises here,
    so the worker refuses to start instead of failing every job through
    `_KNOWN_ERRORS`.
    """
    _ = config.auth, config.graph, config.storage, config.extractors, config.converters, config.index, config.vault
    if config.worker is None:
        raise ConfigError("'worker' section is required in config when running the worker")
    return config.worker


# Exceptions that worker jobs are known to raise.
# Used in catch blocks to distinguish expected failures from unexpected ones.
# Every site catches this constant and none spells it out again: `AuthTransportError`
# was added to the tuple long after the four sites existed, and the one that had
# re-spelled it kept saying `running` forever while the other three had already
# been fixed by the edit.
_KNOWN_ERRORS = (GraphApiError, ExtractorError, ConfigError, TokenRefreshError, AuthTransportError)


@dataclass(frozen=True, slots=True)
class StatusUpdate:
    """What happened to one extractor job."""

    status: str
    items_synced: int
    error_message: str | None


@dataclass(frozen=True, slots=True)
class WorkerServices:
    """Stable infrastructure shared across every job in a worker cycle."""

    config: Config
    engine: Engine
    token_adapter: TokenStoreProtocol
    state_dir: str


def _lock_key(user_id: str, extractor_name: str) -> int:
    """Derive a stable int64 key for PostgreSQL advisory locks."""
    digest = hashlib.sha256(f"{user_id}:{extractor_name}".encode()).digest()
    return struct.unpack(">q", digest[:8])[0]


def try_advisory_lock(engine: Engine, user_id: str, extractor_name: str) -> bool:
    """Try to acquire a PostgreSQL advisory lock. Returns True if acquired."""
    key = _lock_key(user_id, extractor_name)
    with Session(engine) as session:
        result = session.exec(text("SELECT pg_try_advisory_lock(:key)").bindparams(key=key))
        return result.one()[0]


def release_advisory_lock(engine: Engine, user_id: str, extractor_name: str) -> None:
    """Release a PostgreSQL advisory lock."""
    key = _lock_key(user_id, extractor_name)
    with Session(engine) as session:
        session.exec(text("SELECT pg_advisory_unlock(:key)").bindparams(key=key))


def upsert_extractor_status(
    engine: Engine,
    user_id: str,
    extractor_name: str,
    update: StatusUpdate,
) -> None:
    """Insert or update the ExtractorStatus row for a (user, extractor) pair."""
    with Session(engine) as session:
        statement = select(ExtractorStatus).where(
            ExtractorStatus.user_id == user_id,
            ExtractorStatus.extractor_name == extractor_name,
        )
        existing = session.exec(statement).first()
        now = datetime.now(tz=UTC)

        if existing:
            existing.status = update.status
            existing.last_run_at = now
            existing.items_synced = update.items_synced
            existing.error_message = update.error_message
            session.add(existing)
        else:
            row = ExtractorStatus(
                user_id=user_id,
                extractor_name=extractor_name,
                status=update.status,
                last_run_at=now,
                items_synced=update.items_synced,
                error_message=update.error_message,
            )
            session.add(row)
        session.commit()


def get_enabled_users(engine: Engine) -> list[User]:
    """Return all users with enabled=True."""
    with Session(engine) as session:
        statement = select(User).where(User.enabled == True).order_by(User.user_id)  # noqa: E712
        return list(session.exec(statement).all())


def get_user_extractors(engine: Engine, user_id: str) -> list[str]:
    """Return extractor names explicitly enabled for a user. No fallback — no preferences = nothing runs."""
    with Session(engine) as session:
        statement = select(ExtractorPreference.extractor_name).where(
            ExtractorPreference.user_id == user_id,
            ExtractorPreference.enabled == True,  # noqa: E712
        )
        return list(session.exec(statement).all())


def get_due_jobs(engine: Engine, config: Config) -> list[tuple[User, str]]:
    """Return (user, extractor_name) pairs that are due for a sync run."""
    with Session(engine) as session:
        statement = (
            select(User, ExtractorPreference.extractor_name, ExtractorStatus.last_run_at)
            .join(ExtractorPreference, ExtractorPreference.user_id == User.user_id)
            .outerjoin(
                ExtractorStatus,
                (ExtractorStatus.user_id == User.user_id)
                & (ExtractorStatus.extractor_name == ExtractorPreference.extractor_name),
            )
            .where(
                User.enabled == True,  # noqa: E712
                ExtractorPreference.enabled == True,  # noqa: E712
            )
            .order_by(User.user_id)
        )
        rows = session.exec(statement).all()

    due: list[tuple[User, str]] = []
    now = datetime.now(tz=UTC)

    for user, ext_name, last_run_at in rows:
        if ext_name not in EXTRACTORS:
            continue
        _, config_getter = EXTRACTORS[ext_name]
        ext_config = config_getter(config)
        interval_seconds = ext_config.poll_interval_minutes * 60

        if last_run_at is None:
            due.append((user, ext_name))
        else:
            # SQLite strips timezone info; ensure both sides match
            if last_run_at.tzinfo is None:
                last_run_at = last_run_at.replace(tzinfo=UTC)
            if (now - last_run_at).total_seconds() >= interval_seconds:
                due.append((user, ext_name))

    return due


def run_single_extractor(
    services: WorkerServices,
    user: User,
    extractor_name: str,
) -> None:
    """Run one extractor for one user. Unit of work for the thread pool."""
    validate_user_id(user.user_id)
    log.info("worker.job_started", user_id=user.user_id, extractor=extractor_name)
    upsert_extractor_status(services.engine, user.user_id, extractor_name, StatusUpdate("running", 0, None))

    try:
        token_provider = make_web_token_provider(
            services.token_adapter, user.user_id, services.config.auth, services.config.graph.timeout_seconds
        )
        storage = create_user_storage(services.config.storage, user.user_id)

        state = JsonStateStore(Path(services.state_dir) / user.user_id)

        total_items = run_extractors(services.config, token_provider, storage, state, [extractor_name])

        upsert_extractor_status(
            services.engine, user.user_id, extractor_name, StatusUpdate("success", total_items, None)
        )
        log.info("worker.job_completed", user_id=user.user_id, extractor=extractor_name, items=total_items)
    except _KNOWN_ERRORS as exc:
        upsert_extractor_status(services.engine, user.user_id, extractor_name, StatusUpdate("failed", 0, str(exc)))
        log.error("worker.job_failed", user_id=user.user_id, extractor=extractor_name, error=str(exc))
    finally:
        release_advisory_lock(services.engine, user.user_id, extractor_name)


def _run_cycle(services: WorkerServices, max_workers: int) -> None:
    """Execute one polling cycle: get due jobs, acquire locks, submit to pool, collect results."""
    due = get_due_jobs(services.engine, services.config)
    if not due:
        return

    log.info("worker.jobs_due", count=len(due))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {}
        for user, ext_name in due:
            if try_advisory_lock(services.engine, user.user_id, ext_name):
                future = pool.submit(run_single_extractor, services, user, ext_name)
                futures[future] = (user.user_id, ext_name)
            else:
                log.debug("worker.job_locked", user_id=user.user_id, extractor=ext_name)
        for future in as_completed(futures):
            uid, ext = futures[future]
            try:
                future.result()
            except _KNOWN_ERRORS:
                log.error("worker.job_error", user_id=uid, extractor=ext, exc_info=True)
            except Exception:
                log.critical("worker.job_unhandled_error", user_id=uid, extractor=ext, exc_info=True)
                raise


def worker_loop(services: WorkerServices) -> None:
    """Main worker loop. Polls for due jobs, submits to thread pool."""
    worker_config = _require_worker_config(services.config)
    max_workers = worker_config.max_concurrent_jobs
    poll_interval = worker_config.poll_interval_seconds

    log.info("worker.started", max_workers=max_workers, poll_interval=poll_interval, state_dir=services.state_dir)
    Path(services.state_dir).mkdir(parents=True, exist_ok=True)

    try:
        while True:
            try:
                _run_cycle(services, max_workers)
            except _KNOWN_ERRORS:
                log.error("worker.cycle_failed", exc_info=True)
            except Exception:
                log.critical("worker.cycle_unhandled_error", exc_info=True)
                raise

            time.sleep(poll_interval)
    except KeyboardInterrupt:
        log.info("worker.stopped")


def start_worker_thread(services: WorkerServices) -> threading.Event:
    """Start worker loop in a background daemon thread.

    Returns a threading.Event that the caller can set() to stop the loop.
    Used by the Reflex app for single-container deployment.
    """
    worker_config = _require_worker_config(services.config)
    max_workers = worker_config.max_concurrent_jobs
    poll_interval = worker_config.poll_interval_seconds

    stop = threading.Event()

    def _loop() -> None:
        log.info("worker.thread_started", max_workers=max_workers, poll_interval=poll_interval)
        Path(services.state_dir).mkdir(parents=True, exist_ok=True)

        while not stop.is_set():
            try:
                _run_cycle(services, max_workers)
            except _KNOWN_ERRORS:
                log.error("worker.cycle_failed", exc_info=True)
            except Exception:
                log.critical("worker.cycle_unhandled_error", exc_info=True)
                raise
            stop.wait(timeout=poll_interval)

        log.info("worker.thread_stopped")

    thread = threading.Thread(target=_loop, daemon=True, name="sync-worker")
    thread.start()
    return stop
