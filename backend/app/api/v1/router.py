from fastapi import APIRouter
from app.api.v1.endpoints import health, brand, knowledge

api_router = APIRouter()
api_router.include_router(health.router, tags=["Health"])

api_router.include_router(brand.router, prefix="/brand", tags=["Brand Constitution"])
api_router.include_router(knowledge.router, prefix="/knowledge", tags=["Knowledge"])
