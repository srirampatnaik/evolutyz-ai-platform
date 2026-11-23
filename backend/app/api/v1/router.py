from fastapi import APIRouter
from app.api.v1.endpoints import health, brand, knowledge, blog

api_router = APIRouter()
api_router.include_router(health.router, tags=["Health"])

api_router.include_router(brand.router, prefix="/brand", tags=["Brand Constitution"])
api_router.include_router(knowledge.router, prefix="/knowledge", tags=["Knowledge"])
api_router.include_router(blog.router, prefix="/blog", tags=["Blog Writing Agent"])
