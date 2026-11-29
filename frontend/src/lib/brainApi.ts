// Read-only client for the Company Brain overview. Uses only existing authorised GET endpoints; every call can fail
// with 401/403 depending on the identity, and the UI degrades gracefully instead of inventing data.
import { API_BASE_URL, ApiError, getIdentity, headers, parse } from "@/lib/blogApi";

const BASE = `${API_BASE_URL}/api/v1`;

export interface KnowledgeSource {
  id: string; title: string; source_type: string; source_url: string | null; scope: string; approval_status: string;
  access_classification: string; crawl_status: string; last_crawled_at: string | null; created_at: string;
}
export interface KnowledgeDocument {
  id: string; source_id: string; title: string; status: string; chunk_count: number | null; approval_status: string;
  usage_permission: string; provenance_class: string; document_category: string | null; source_url: string | null; processed_at: string | null;
}
export interface ConstitutionSummary { id: string; scope: string; version_number: number; status: string; is_active: boolean; title: string; approved_at: string | null; reviewer_id: string | null }
export interface ConstitutionRules {
  company_identity?: { brand_name?: string | null; tagline?: string | null; website?: string | null; boilerplate?: string | null };
  company_description?: { short?: string | null; long?: string | null };
  positioning?: { statement?: string | null; differentiators?: string[] };
  services?: { name: string; description?: string | null; capabilities?: string[] }[];
  target_audiences?: { name: string; description?: string | null }[];
  voice_and_tone?: { voice_attributes?: unknown[]; tone_by_context?: Record<string, string> };
  writing_style?: { point_of_view?: string | null; reading_level?: string | null; spelling_variant?: string | null };
  banned_phrases?: { phrase: string }[];
  restricted_claims?: { claim: string }[];
  approved_claims?: { claim?: string }[];
  preferred_terminology?: { term: string }[];
  visual_identity?: { colors?: unknown[]; typography?: unknown[]; logo_rules?: unknown[] };
}
export interface ConstitutionDetail extends ConstitutionSummary { change_summary?: string | null; rules: ConstitutionRules }

async function get<T>(path: string): Promise<T> {
  let res: Response;
  const id = getIdentity();
  const extra = id.brainRead === false ? [] : ["knowledge_reviewer", "brand_reviewer"];
  try { res = await fetch(`${BASE}${path}`, { cache: "no-store", headers: headers(false, extra) }); }
  catch { throw new ApiError(0, "NETWORK", "Cannot reach the backend."); }
  if (!res.ok) throw await parse(res);
  return (await res.json()) as T;
}

export const brainApi = {
  sources: () => get<KnowledgeSource[]>("/knowledge/sources?limit=200"),
  documents: () => get<KnowledgeDocument[]>("/knowledge/documents?limit=200"),
  activeConstitution: async (scope = "corporate"): Promise<ConstitutionDetail | null> => {
    const list = await get<ConstitutionSummary[]>(`/brand/constitutions?scope=${encodeURIComponent(scope)}&status=APPROVED&limit=20`);
    const active = list.find((c) => c.is_active) ?? list[0];
    return active ? get<ConstitutionDetail>(`/brand/constitutions/${active.id}`) : null;
  },
};

export interface EvaluationOverview {
  scope: string; policy: string; notice: string;
  constitution: { version: number; status: string; label: string; rules: Record<string, unknown> } | null;
  documents: { id: string; title: string; source_url: string | null; category: string | null; approval_status: string; label: string; source_title: string }[];
}
export const evaluationOverview = () => get<EvaluationOverview>("/evaluation/overview");
