import { HealthResponse } from "@/types/health";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export async function fetchBackendHealth(): Promise<HealthResponse> {
  try {
    const res = await fetch(`${API_BASE_URL}/api/v1/health`, {
      cache: "no-store",
      headers: {
        Accept: "application/json",
      },
    });

    if (!res.ok) {
      throw new Error(`Health check returned HTTP ${res.status}`);
    }

    return await res.json();
  } catch (error) {
    return {
      status: "unhealthy",
      project: "Evolutyz AI Marketing Platform",
      version: "0.1.0",
      environment: "unknown",
      database: {
        status: "disconnected",
        pgvector_available: false,
        error: error instanceof Error ? error.message : "Failed to connect to backend",
      },
      redis: {
        status: "disconnected",
        error: error instanceof Error ? error.message : "Failed to connect to backend",
      },
    };
  }
}

