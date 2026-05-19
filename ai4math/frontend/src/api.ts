export type JsonPrimitive = string | number | boolean | null;
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };
export type JsonRecord = { [key: string]: JsonValue };

export interface ApiConfig {
  baseUrl: string;
  productApiKey?: string;
}

export interface FormalizeRequest {
  problem: string;
  language_hint?: string | null;
  domain_hint?: string | null;
  max_candidates: number;
}

export interface LeanCheckResult {
  status?: string;
  classification?: string;
  passed?: boolean;
  message?: string;
  stderr?: string;
  stdout?: string;
  error_count?: number;
  [key: string]: unknown;
}

export interface RetrievedCandidate {
  source?: string;
  name?: string;
  lean_type?: string;
  import_module?: string;
  score?: number;
  why_relevant?: string;
  raw_result?: unknown;
  [key: string]: unknown;
}

export interface Candidate {
  candidate_id: string;
  task_id?: string;
  task_status?: string;
  theorem_name: string;
  lean_code: string;
  imports?: string[];
  formalization_notes?: string[];
  possible_issues?: string[];
  confidence?: number;
  lean_check_result?: LeanCheckResult | null;
  validation_runs?: unknown[];
  validation_report?: unknown;
  validation_score?: number | null;
  validation_verdict?: string | null;
  generated_by?: string | null;
  generation_model?: string | null;
  generation_prompt_hash?: string | null;
  generation_prompt_version?: string | null;
  [key: string]: unknown;
}

export interface PipelineError {
  stage?: string;
  message?: string;
  error_type?: string;
  details?: unknown;
  retryable?: boolean;
  task_id?: string;
  [key: string]: unknown;
}

export interface TimingStage {
  name: string;
  duration_ms: number;
  skipped?: boolean;
  [key: string]: unknown;
}

export interface TimingTrace {
  total_ms: number;
  stages: TimingStage[];
  [key: string]: unknown;
}

export interface FormalizationTask {
  task_id: string;
  status: string;
  original_problem?: string;
  canonical_english?: string | null;
  normalized_intent?: unknown;
  retrieved_candidates?: RetrievedCandidate[];
  candidates?: Candidate[];
  best_candidate?: Candidate | null;
  lean_check_result?: LeanCheckResult | null;
  validation_report?: unknown;
  validation_score?: number | null;
  validation_verdict?: string | null;
  language_hint?: string | null;
  domain_hint?: string | null;
  max_candidates?: number;
  llm_calls?: unknown[];
  errors?: PipelineError[];
  timings?: TimingTrace | null;
  [key: string]: unknown;
}

export interface ReviewResponse {
  candidate_id: string;
  task_id: string;
  decision: "ACCEPTED" | "REJECTED" | string;
  task_status: string;
  review_id: string;
  accepted_formalization_id?: string | null;
  notes?: string | null;
  reason?: string | null;
  validation_verdict?: string | null;
  validation_score?: number | null;
  [key: string]: unknown;
}

export class ApiError extends Error {
  status: number | null;
  responseBody: unknown;
  retryAfter: string | null;

  constructor(
    message: string,
    options: {
    status: number | null;
    responseBody?: unknown;
    retryAfter?: string | null;
  }
  ) {
    super(message);
    this.name = "ApiError";
    this.status = options.status;
    this.responseBody = options.responseBody;
    this.retryAfter = options.retryAfter ?? null;
  }
}

export async function getHealth(config: ApiConfig): Promise<{ status: string }> {
  return apiRequest(config, "/health");
}

export async function formalize(
  config: ApiConfig,
  request: FormalizeRequest
): Promise<FormalizationTask> {
  return apiRequest(config, "/formalize", {
    method: "POST",
    body: request
  });
}

export async function getTask(
  config: ApiConfig,
  taskId: string
): Promise<FormalizationTask> {
  return apiRequest(config, `/formalize/${encodeURIComponent(taskId)}`);
}

export async function getCandidate(
  config: ApiConfig,
  candidateId: string
): Promise<Candidate> {
  return apiRequest(config, `/candidates/${encodeURIComponent(candidateId)}`);
}

export async function acceptCandidate(
  config: ApiConfig,
  candidateId: string,
  request: { accepted_by: string; notes?: string | null }
): Promise<ReviewResponse> {
  return apiRequest(config, `/review/${encodeURIComponent(candidateId)}/accept`, {
    method: "POST",
    body: request
  });
}

export async function rejectCandidate(
  config: ApiConfig,
  candidateId: string,
  request: { rejected_by: string; reason: string }
): Promise<ReviewResponse> {
  return apiRequest(config, `/review/${encodeURIComponent(candidateId)}/reject`, {
    method: "POST",
    body: request
  });
}

interface RequestOptions {
  method?: "GET" | "POST";
  body?: unknown;
}

async function apiRequest<T>(
  config: ApiConfig,
  path: string,
  options: RequestOptions = {}
): Promise<T> {
  const headers = new Headers();
  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
  }

  const productApiKey = config.productApiKey?.trim();
  if (productApiKey) {
    headers.set("X-AI4Math-API-Key", productApiKey);
  }

  let response: Response;
  try {
    response = await fetch(buildUrl(config.baseUrl, path), {
      method: options.method ?? "GET",
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body)
    });
  } catch (error) {
    throw new ApiError(
      error instanceof Error
        ? `Network error: ${error.message}`
        : "Network error while calling AI4Math backend",
      { status: null }
    );
  }

  const responseBody = await parseResponseBody(response);
  if (!response.ok) {
    throw new ApiError(errorMessage(response.status, responseBody), {
      status: response.status,
      responseBody,
      retryAfter: response.headers.get("Retry-After")
    });
  }

  return responseBody as T;
}

function buildUrl(baseUrl: string, path: string): string {
  const normalizedBase = baseUrl.trim() || "http://127.0.0.1:8000";
  return `${normalizedBase.replace(/\/+$/, "")}${path}`;
}

async function parseResponseBody(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) {
    return null;
  }
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

function errorMessage(status: number, responseBody: unknown): string {
  const detail = extractDetail(responseBody);
  if (detail) {
    return `HTTP ${status}: ${detail}`;
  }
  return `HTTP ${status}: AI4Math backend request failed`;
}

function extractDetail(value: unknown): string | null {
  if (typeof value === "string") {
    return value;
  }
  if (value && typeof value === "object" && "detail" in value) {
    const detail = (value as { detail?: unknown }).detail;
    if (typeof detail === "string") {
      return detail;
    }
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          if (item && typeof item === "object" && "msg" in item) {
            return String((item as { msg?: unknown }).msg);
          }
          return String(item);
        })
        .join("; ");
    }
    if (detail !== undefined) {
      return JSON.stringify(detail);
    }
  }
  return null;
}
