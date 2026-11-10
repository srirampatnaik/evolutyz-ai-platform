export interface DatabaseHealth {
  status: string;
  pgvector_available: boolean;
  pgvector_version?: string | null;
  error?: string | null;
}

export interface RedisHealth {
  status: string;
  redis_version?: string | null;
  error?: string | null;
}

export interface HealthResponse {
  status: "ok" | "degraded" | "unhealthy" | "error";
  project: string;
  version: string;
  environment: string;
  database: DatabaseHealth;
  redis: RedisHealth;
}

