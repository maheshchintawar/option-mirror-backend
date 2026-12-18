from fastapi import APIRouter

from app.api.v1 import accounts, auth, engine

api_router = APIRouter()

api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(accounts.router, prefix="/accounts", tags=["accounts"])
api_router.include_router(engine.router, prefix="", tags=["engine"])

# As each area is built, its router gets included here, e.g.:
# from app.api.v1 import dashboard
# api_router.include_router(dashboard.router, prefix="/dashboard", tags=["dashboard"])


@api_router.get("/ping")
def ping():
    return {"status": "ok"}
