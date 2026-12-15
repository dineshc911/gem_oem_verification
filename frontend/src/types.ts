// Shapes of the backend /api/v1 payloads used by the UI.

export interface AgentCfg { key: string; label: string }

export interface ItemCfg {
  id: string;
  label: string;
  weight: number;
  kind?: string;
  check?: string;
  fields?: string[];
  prefix?: string | string[];
}

export interface SectionCfg {
  id: string;
  title: string;
  short?: string;
  subtitle: string;
  items: ItemCfg[];
  agents?: string[];
}

export interface DemoCase { id: string; title: string; entity_name: string; gstin: string }

export interface UiConfig {
  stream_start?: boolean;  // true on a serverless host: the run is started and followed over one streaming request
  execution_mode: string;
  registry_configured: boolean;
  missing_live_credentials: string[];
  demo_cases: DemoCase[];
  agents: AgentCfg[];
  sections: SectionCfg[];
}

export interface EventMetadata {
  mode?: string;
  field?: string;
  observed?: string;
  excerpt?: string;
  url?: string;
  source?: string;
  synthetic?: boolean;
  prefetch?: boolean;
  cache_hit?: boolean;
}

export interface StreamEvent {
  event_type: string;
  agent_name: string;
  tool_name?: string;
  message: string;
  execution_status?: string;
  metadata?: EventMetadata;
}

export type ItemStatus = 'verified' | 'partial' | 'mismatch' | 'not_verified' | 'not_checked';

export interface Citation { source: string; site: string; url?: string | null; value?: string | null; access?: string }

export interface ProfileItem {
  id: string;
  check?: string;
  notes?: string;
  score_reason?: string;
  notes_source?: string;
  l2?: { stance: 'confirms' | 'contradicts' | 'adds' | 'no_data'; finding: string };
  score_source?: string;
  ai_agreement?: number;
  earned?: number;
  weight?: number;
  citations?: Citation[];
  status: ItemStatus;
  kind?: string;
  value?: string;
  reason?: string;
  detail?: string;
  url?: string;
  source?: string;
  synthetic?: boolean;
}

export interface ProfileSection { id: string; score: number; max: number; items: ProfileItem[] }

export interface LbDirector { name: string; nationality?: string; border?: string | boolean | null }
export interface LbHolder { name: string; kind?: string; country?: string; border?: string | boolean | null; pct: number }
export interface TreeNode {
  id: string; name: string; kind: string; country: string; border: boolean; depth: number; eff_pct: number | null;
  director: { role: string; din?: string | null; proof?: string } | null;
}
export interface TreeLink { from: string; to: string; pct: number | null }
export interface OwnerTree { root: string; nodes: TreeNode[]; links: TreeLink[]; max_depth: number }
export interface LandBorder {
  tree?: OwnerTree;
  directors: LbDirector[];
  holders: LbHolder[];
  registered_address?: string;
  border_direct_pct: number;
}

export interface Flag { severity: string; message: string }

export interface Profile {
  score: number;
  band: string;
  flags: Flag[];
  coverage_pct: number;
  version: string;
  status: string;
  sections: ProfileSection[];
  land_border: LandBorder;
  level2_done?: boolean;
  level2?: Level2Compare;
}

export interface Recommendation { recommendation?: string; synthetic_notice?: string }
export interface ProfileResponse { profile: Profile; recommendation: Recommendation }

export interface StartResponse { application_id: string; entity_name: string; gstin: string; mode: string }
export interface StartBody { entity_name: string; gstin: string; demo_case_id?: string }
export interface StatusResponse { state: string; error?: string }

export interface L2Head { level: number; revision: number; score: number; band: string; coverage_pct?: number; score_version?: string }
export interface Level2Compare {
  level1: L2Head; level2: L2Head; delta: number; summary: string; reassessed: number; reassess_error: string; model: string | null;
  sections: Array<{ id: string; title: string; before: number; after: number; max: number; delta: number }>;
  added: Array<{ id: string; section?: string; label?: string; status_before?: string; status_after: string; earned_before: number; earned_after: number; weight?: number; value?: string | null; source?: string | null }>;
  still_missing: Array<{ id: string; section?: string; label?: string; weight?: number; status: string; why?: string }>;
  kept: number;
  record: { original_chars: number; sent_chars: number; shortened: boolean };
}
export interface Level2Step { type: string; message: string; metadata?: Record<string, unknown>; execution_status?: string }
export interface Level2Response { available: boolean; cin: string; message?: string; score_before?: number; score_after?: number }
