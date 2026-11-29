from fastapi import APIRouter, Depends
from app.api.v1.endpoints import admin, auth, blog, blog_jobs, brand, evaluation, health, knowledge
from app.core.config import settings

api_router = APIRouter()
api_router.include_router(health.router, tags=["Health"],
                          dependencies=[Depends(health.hosted_admin_guard)] if settings.is_hosted else [])
api_router.include_router(auth.router, prefix="/auth", tags=["Authentication"])
api_router.include_router(admin.router, prefix="/admin", tags=["Administration"])
api_router.include_router(evaluation.router, prefix="/evaluation", tags=["Early Access evaluation"])

if not settings.is_hosted:
    # The hosted Early Access service exposes NO brand / knowledge management API: those are administered offline (see
    # scripts/hosted/init_evaluation_set.py) and reviewed read-only through /evaluation/overview. Smaller attack surface, and the
    # knowledge upload path needs Celery, which the hosted image does not contain.
    api_router.include_router(brand.router, prefix="/brand", tags=["Brand Constitution"])
    api_router.include_router(knowledge.router, prefix="/knowledge", tags=["Knowledge"])
api_router.include_router(blog.router, prefix="/blog", tags=["Blog Writing Agent"])
api_router.include_router(blog_jobs.router, prefix="/blog", tags=["Blog Generation Jobs"])
