from typing import Any, Dict, Optional
from pydantic import BaseModel, Field


class ServiceHealth(BaseModel):
    status: str
    error: Optional[str] = None
    details: Optional[Dict[str, Any]] = None


class DatabaseHealth(BaseModel):
    status: str
    pgvector_available: bool = False
    pgvector_version: Optional[str] = None
    error: Optional[str] = None


class RedisHealth(BaseModel):
    status: str
    redis_version: Optional[str] = None
    error: Optional[str] = None


class HealthResponse(BaseModel):
    status: str = Field(description="Overall health status: ok, degraded, or unhealthy")
    project: str
    version: str
    environment: str
    database: DatabaseHealth
    redis: RedisHealth

