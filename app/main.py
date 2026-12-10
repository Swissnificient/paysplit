from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.modules.auth.routes import router as auth_router
from app.modules.kyc.routes import router as kyc_router
from app.modules.payments.routes import router as payments_router
from app.modules.resources.routes import router as resources_router
from app.modules.splits.routes import router as splits_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.config import settings
    from app.database import init_db

    if settings.auto_create_tables:
        init_db()
    yield


app = FastAPI(
    title="PaySplit API",
    description="Automated salary allocation and payment API",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(auth_router)
app.include_router(kyc_router)
app.include_router(resources_router)
app.include_router(splits_router)
app.include_router(payments_router)


@app.get("/health", tags=["Health"])
def health_check():
    return {
        "status": "healthy",
        "service": "paysplit-api",
    }
