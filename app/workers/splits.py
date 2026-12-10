import argparse
import asyncio
import logging

from fastapi import HTTPException
from sqlalchemy import select

from app.database import SessionLocal
from app.models import SplitExecution, SplitJob, User
from app.modules.splits.routes import execute_split
from app.schemas import SplitExecute

logger = logging.getLogger(__name__)


def process_split_job(job_id: str) -> None:
    with SessionLocal() as db:
        job = db.scalar(select(SplitJob).where(SplitJob.id == job_id).with_for_update())
        if job is None or job.status != "queued":
            return
        job.status = "processing"
        db.commit()
        user = db.get(User, job.owner_id)
        if user is None:
            job.status = "failed"
            db.commit()
            return

        try:
            execute_split(
                SplitExecute(payment_id=job.payment_id),
                user,
                db,
                job.idempotency_key,
            )
        except HTTPException as exc:
            existing_execution = db.scalar(
                select(SplitExecution.id).where(
                    SplitExecution.payment_id == job.payment_id
                )
            )
            job.status = "completed" if existing_execution else "failed"
            db.commit()
            logger.warning(
                "Automatic split job %s ended with HTTP %s",
                job.id,
                exc.status_code,
            )
            return

        job.status = "completed"
        db.commit()


def process_queued_split_jobs() -> int:
    with SessionLocal() as db:
        job_ids = list(
            db.scalars(
                select(SplitJob.id)
                .where(SplitJob.status == "queued")
                .order_by(SplitJob.created_at)
                .limit(50)
            )
        )
    for job_id in job_ids:
        process_split_job(job_id)
    return len(job_ids)


async def run_worker(once: bool) -> None:
    logging.basicConfig(level=logging.INFO)
    while True:
        count = process_queued_split_jobs()
        if once:
            return
        if count == 0:
            await asyncio.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Process PaySplit automatic splits")
    parser.add_argument("--once", action="store_true")
    asyncio.run(run_worker(parser.parse_args().once))
