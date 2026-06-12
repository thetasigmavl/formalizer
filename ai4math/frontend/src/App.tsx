import {
  Activity,
  AlertCircle,
  CheckCircle2,
  ClipboardCheck,
  Copy,
  Database,
  FileText,
  Loader2,
  Play,
  RefreshCw,
  Search,
  Settings2,
  ShieldCheck,
  XCircle
} from "lucide-react";
import { FormEvent, ReactNode, useEffect, useMemo, useState } from "react";

import {
  ApiConfig,
  ApiError,
  Candidate,
  FormalizationTask,
  ReviewResponse,
  RetrievedCandidate,
  TimingTrace,
  acceptCandidate,
  formalize,
  getCandidate,
  getHealth,
  getTask,
  rejectCandidate
} from "./api";

const PUBLIC_MODE = envFlag(import.meta.env.VITE_AI4MATH_PUBLIC_MODE);
const DEFAULT_API_BASE_URL =
  import.meta.env.VITE_AI4MATH_API_BASE_URL ||
  (PUBLIC_MODE && typeof window !== "undefined"
    ? window.location.origin
    : "http://127.0.0.1:8000");

const STORAGE_BASE_URL = "ai4math.api_base_url";
const STORAGE_PRODUCT_KEY = "ai4math.product_api_key";
const STORAGE_REVIEWER = "ai4math.reviewer_id";
const POLL_INTERVAL_MS = 2500;
const TERMINAL_TASK_STATUSES = new Set(["HUMAN_REVIEW", "HUMAN_ACCEPTED", "REJECTED"]);
const IN_PROGRESS_TASK_STATUSES = new Set([
  "PENDING",
  "RUNNING",
  "CREATED",
  "CANONICALIZED",
  "NORMALIZED",
  "RETRIEVED",
  "GENERATED",
  "LEAN_CHECKED",
  "VALIDATED"
]);

type LoadState = "idle" | "loading" | "success" | "error";

interface HealthState {
  state: LoadState | "unknown";
  message: string;
}

interface AppError {
  message: string;
  status: number | null;
  retryAfter: string | null;
  body?: unknown;
}

function App() {
  const [apiBaseUrl, setApiBaseUrl] = useStoredString(
    STORAGE_BASE_URL,
    DEFAULT_API_BASE_URL,
    { persist: !PUBLIC_MODE }
  );
  const [productApiKey, setProductApiKey] = useStoredString(STORAGE_PRODUCT_KEY, "", {
    persist: !PUBLIC_MODE
  });
  const [reviewerId, setReviewerId] = useStoredString(STORAGE_REVIEWER, "local-reviewer");

  const [health, setHealth] = useState<HealthState>({
    state: "unknown",
    message: "Not checked"
  });
  const [problem, setProblem] = useState(
    "The sum of the first n odd numbers is n squared."
  );
  const [languageHint, setLanguageHint] = useState("");
  const [domainHint, setDomainHint] = useState(PUBLIC_MODE ? "" : "number_theory");
  const [maxCandidates, setMaxCandidates] = useState(1);

  const [task, setTask] = useState<FormalizationTask | null>(null);
  const [selectedCandidateId, setSelectedCandidateId] = useState<string | null>(null);
  const [candidateDetail, setCandidateDetail] = useState<Candidate | null>(null);
  const [reviewResponse, setReviewResponse] = useState<ReviewResponse | null>(null);
  const [reviewNotes, setReviewNotes] = useState("");
  const [rejectReason, setRejectReason] = useState("");
  const [requestState, setRequestState] = useState<LoadState>("idle");
  const [isPolling, setIsPolling] = useState(false);
  const [candidateState, setCandidateState] = useState<LoadState>("idle");
  const [reviewState, setReviewState] = useState<LoadState>("idle");
  const [reviewAction, setReviewAction] = useState<"accept" | "reject" | null>(null);
  const [appError, setAppError] = useState<AppError | null>(null);
  const [pollingError, setPollingError] = useState<AppError | null>(null);
  const [reviewError, setReviewError] = useState<AppError | null>(null);

  const apiConfig = useMemo<ApiConfig>(
    () => ({
      baseUrl: apiBaseUrl,
      productApiKey: PUBLIC_MODE ? undefined : productApiKey
    }),
    [apiBaseUrl, productApiKey]
  );

  const selectedCandidate = useMemo(() => {
    if (!selectedCandidateId) {
      return null;
    }
    if (candidateDetail?.candidate_id === selectedCandidateId) {
      return candidateDetail;
    }
    return (
      task?.candidates?.find(
        (candidate) => candidate.candidate_id === selectedCandidateId
      ) ?? null
    );
  }, [candidateDetail, selectedCandidateId, task]);

  useEffect(() => {
    void checkHealth();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const taskId = task?.task_id;
    if (!taskId || isTerminalStatus(task.status) || !isInProgressStatus(task.status)) {
      setIsPolling(false);
      return;
    }
    const activeTaskId: string = taskId;

    let cancelled = false;
    let requestInFlight = false;
    let timer: number | undefined;
    setIsPolling(true);
    setPollingError(null);

    async function pollCurrentTask() {
      if (cancelled || requestInFlight) {
        return;
      }
      requestInFlight = true;
      try {
        const response = await getTask(apiConfig, activeTaskId);
        if (cancelled) {
          return;
        }
        setTask(response);
        selectCandidateFromTask(response);
        setRequestState("success");
        setPollingError(null);
        if (isInProgressStatus(response.status)) {
          setIsPolling(true);
          return;
        }
        setIsPolling(false);
        if (timer !== undefined) {
          window.clearInterval(timer);
        }
      } catch (error) {
        if (!cancelled) {
          setPollingError(toPollingError(error));
          setIsPolling(true);
        }
      } finally {
        requestInFlight = false;
      }
    }

    timer = window.setInterval(() => {
      void pollCurrentTask();
    }, POLL_INTERVAL_MS);
    void pollCurrentTask();

    return () => {
      cancelled = true;
      if (timer !== undefined) {
        window.clearInterval(timer);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apiConfig, task?.task_id, task?.status]);

  async function checkHealth() {
    setHealth({ state: "loading", message: "Checking" });
    try {
      const response = await getHealth(apiConfig);
      setHealth({
        state: "success",
        message: response.status === "ok" ? "Online" : response.status
      });
    } catch (error) {
      setHealth({ state: "error", message: toAppError(error).message });
    }
  }

  async function submitFormalization(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmedProblem = problem.trim();
    if (!trimmedProblem) {
      setAppError({
        message: "Problem is required.",
        status: null,
        retryAfter: null
      });
      return;
    }

    setRequestState("loading");
    setAppError(null);
    setReviewError(null);
    setReviewResponse(null);
    setReviewAction(null);
    setCandidateDetail(null);
    setPollingError(null);

    try {
      const response = await formalize(apiConfig, {
        problem: trimmedProblem,
        language_hint: PUBLIC_MODE ? null : languageHint || null,
        domain_hint: PUBLIC_MODE ? null : domainHint || null,
        max_candidates: PUBLIC_MODE ? 1 : clampMaxCandidates(maxCandidates)
      });
      setTask(response);
      selectCandidateFromTask(response);
      setRequestState("success");
      setPollingError(null);
    } catch (error) {
      setAppError(toAppError(error));
      setRequestState("error");
    }
  }

  async function refreshTask(options: { silent?: boolean; fromPolling?: boolean } = {}) {
    if (!task?.task_id) {
      return;
    }
    if (!options.silent) {
      setRequestState("loading");
      setAppError(null);
      setPollingError(null);
    }
    try {
      const response = await getTask(apiConfig, task.task_id);
      setTask(response);
      selectCandidateFromTask(response);
      setRequestState("success");
      setIsPolling(isInProgressStatus(response.status));
      setPollingError(null);
    } catch (error) {
      if (options.fromPolling) {
        setPollingError(toPollingError(error));
      } else {
        setAppError(toAppError(error));
        setRequestState("error");
      }
    }
  }

  function selectCandidateFromTask(nextTask: FormalizationTask) {
    const nextCandidateId =
      nextTask.best_candidate?.candidate_id ??
      nextTask.candidates?.[0]?.candidate_id ??
      null;
    setCandidateDetail((current) => {
      if (!current) {
        return null;
      }
      return (
        nextTask.candidates?.find(
          (candidate) => candidate.candidate_id === current.candidate_id
        ) ?? null
      );
    });
    setSelectedCandidateId((current) => {
      if (
        current &&
        nextTask.candidates?.some((candidate) => candidate.candidate_id === current)
      ) {
        return current;
      }
      return nextCandidateId;
    });
    if (!nextCandidateId) {
      setCandidateDetail(null);
    }
  }

  async function loadCandidateDetail(candidateId: string) {
    setSelectedCandidateId(candidateId);
    setCandidateState("loading");
    setAppError(null);
    setReviewError(null);
    setReviewResponse(null);
    try {
      const response = await getCandidate(apiConfig, candidateId);
      setCandidateDetail(response);
      setCandidateState("success");
    } catch (error) {
      setAppError(toAppError(error));
      setCandidateState("error");
    }
  }

  async function acceptSelectedCandidate() {
    if (!selectedCandidateId || !reviewerId.trim()) {
      return;
    }
    setReviewState("loading");
    setReviewAction("accept");
    setReviewError(null);
    try {
      const response = await acceptCandidate(apiConfig, selectedCandidateId, {
        accepted_by: reviewerId.trim(),
        notes: reviewNotes.trim() || null
      });
      setReviewResponse(response);
      setReviewState("success");
      if (response.task_id) {
        const refreshed = await getTask(apiConfig, response.task_id);
        setTask(refreshed);
      }
    } catch (error) {
      setReviewError(toAppError(error));
      setReviewState("error");
    } finally {
      setReviewAction(null);
    }
  }

  async function rejectSelectedCandidate() {
    if (!selectedCandidateId || !reviewerId.trim() || !rejectReason.trim()) {
      return;
    }
    setReviewState("loading");
    setReviewAction("reject");
    setReviewError(null);
    try {
      const response = await rejectCandidate(apiConfig, selectedCandidateId, {
        rejected_by: reviewerId.trim(),
        reason: rejectReason.trim()
      });
      setReviewResponse(response);
      setReviewState("success");
      if (response.task_id) {
        const refreshed = await getTask(apiConfig, response.task_id);
        setTask(refreshed);
      }
    } catch (error) {
      setReviewError(toAppError(error));
      setReviewState("error");
    } finally {
      setReviewAction(null);
    }
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <ShieldCheck aria-hidden="true" />
          <div>
            <h1>AI4Math</h1>
            <span>{PUBLIC_MODE ? "Public theorem formalizer" : "Formalization workbench"}</span>
          </div>
        </div>

        <div className={PUBLIC_MODE ? "connection-panel public-mode" : "connection-panel"}>
          <StatusPill state={health.state} label="Backend" value={health.message} />
          <button
            className="icon-button"
            type="button"
            onClick={() => void checkHealth()}
            title="Check backend health"
            aria-label="Check backend health"
          >
            <RefreshCw aria-hidden="true" />
          </button>
          {!PUBLIC_MODE ? (
            <label className="compact-field base-url-field">
              <span>API base URL</span>
              <input
                value={apiBaseUrl}
                onChange={(event) => setApiBaseUrl(event.target.value)}
                placeholder="http://127.0.0.1:8000"
              />
            </label>
          ) : null}
          {!PUBLIC_MODE ? (
            <label className="compact-field key-field">
              <span>Product API key</span>
              <div className="key-input-row">
                <input
                  type="password"
                  value={productApiKey}
                  onChange={(event) => setProductApiKey(event.target.value)}
                  placeholder="Optional"
                  autoComplete="off"
                />
                {productApiKey ? (
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => setProductApiKey("")}
                  >
                    Clear
                  </button>
                ) : null}
              </div>
            </label>
          ) : null}
        </div>
      </header>

      <main className="workspace">
        <section className="panel submit-panel" aria-labelledby="submit-title">
          <div className="section-heading">
            <FileText aria-hidden="true" />
            <h2 id="submit-title">Problem</h2>
          </div>
          <form onSubmit={(event) => void submitFormalization(event)}>
            <label className="stacked-field">
              <span>Natural-language theorem</span>
              <textarea
                value={problem}
                onChange={(event) => setProblem(event.target.value)}
                rows={8}
              />
            </label>

            {!PUBLIC_MODE ? (
              <div className="form-grid">
                <label className="stacked-field">
                  <span>Language</span>
                  <select
                    value={languageHint}
                    onChange={(event) => setLanguageHint(event.target.value)}
                  >
                    <option value="">Auto</option>
                    <option value="en">English</option>
                    <option value="zh">Chinese</option>
                  </select>
                </label>
                <label className="stacked-field">
                  <span>Domain</span>
                  <select
                    value={domainHint}
                    onChange={(event) => setDomainHint(event.target.value)}
                    title={domainHint || "Auto"}
                  >
                    <option value="">Auto</option>
                    <option value="number_theory">Number theory</option>
                    <option value="group_theory">Group theory</option>
                  </select>
                </label>
                <label className="stacked-field">
                  <span>Max candidates</span>
                  <input
                    type="number"
                    min={1}
                    max={10}
                    value={maxCandidates}
                    onChange={(event) => setMaxCandidates(Number(event.target.value))}
                  />
                </label>
              </div>
            ) : null}

            <button className="primary-button" type="submit" disabled={requestState === "loading"}>
              {requestState === "loading" ? (
                <Loader2 className="spin" aria-hidden="true" />
              ) : (
                <Play aria-hidden="true" />
              )}
              Formalize
            </button>
          </form>
        </section>

        <section className="panel result-panel" aria-labelledby="result-title">
          <div className="section-heading action-heading">
            <div>
              <div className="heading-with-icon">
                <Activity aria-hidden="true" />
                <h2 id="result-title">Task Result</h2>
              </div>
              {task?.task_id ? <code className="inline-id">{shortId(task.task_id)}</code> : null}
            </div>
            <button
              className="secondary-button"
              type="button"
              onClick={() => void refreshTask()}
              disabled={!task || requestState === "loading"}
            >
              {isPolling ? (
                <Loader2 className="spin" aria-hidden="true" />
              ) : (
                <RefreshCw aria-hidden="true" />
              )}
              {isPolling ? "Polling" : "Refresh"}
            </button>
          </div>

          {appError ? <ErrorNotice error={appError} /> : null}
          {pollingError ? <ErrorNotice error={pollingError} /> : null}

          {task ? (
            <TaskOverview task={task} selectedCandidate={selectedCandidate} />
          ) : (
            <EmptyState
              icon={<Search aria-hidden="true" />}
              title="No task yet"
              body="Submit a theorem to inspect the backend pipeline output."
            />
          )}
        </section>

        <section className="panel intent-panel" aria-labelledby="intent-title">
          <div className="section-heading">
            <Settings2 aria-hidden="true" />
            <h2 id="intent-title">Intent</h2>
          </div>
          {task ? (
            <IntentSummary task={task} />
          ) : (
            <EmptyState title="Waiting for canonicalization" body="Intent data appears after a task completes." />
          )}
        </section>

        <section className="panel retrieval-panel" aria-labelledby="retrieval-title">
          <div className="section-heading">
            <Database aria-hidden="true" />
            <h2 id="retrieval-title">Retrieval Evidence</h2>
          </div>
          <RetrievedCandidates candidates={task?.retrieved_candidates ?? []} />
        </section>

        <section className="panel candidates-panel" aria-labelledby="candidates-title">
          <div className="section-heading">
            <ClipboardCheck aria-hidden="true" />
            <h2 id="candidates-title">Candidates</h2>
          </div>
          <CandidateList
            candidates={task?.candidates ?? []}
            selectedCandidateId={selectedCandidateId}
            onSelect={(candidateId) => void loadCandidateDetail(candidateId)}
          />
        </section>

        <section className="panel candidate-detail-panel" aria-labelledby="candidate-detail-title">
          <div className="section-heading action-heading">
            <div className="heading-with-icon">
              <FileText aria-hidden="true" />
              <h2 id="candidate-detail-title">Candidate Detail</h2>
            </div>
            <button
              className="secondary-button"
              type="button"
              disabled={!selectedCandidateId || candidateState === "loading"}
              onClick={() =>
                selectedCandidateId
                  ? void loadCandidateDetail(selectedCandidateId)
                  : undefined
              }
            >
              {candidateState === "loading" ? (
                <Loader2 className="spin" aria-hidden="true" />
              ) : (
                <RefreshCw aria-hidden="true" />
              )}
              Detail
            </button>
          </div>
          {selectedCandidate ? (
            <CandidateDetail candidate={selectedCandidate} task={task} />
          ) : (
            <EmptyState title="No candidate selected" body="Select a generated theorem candidate." />
          )}
        </section>

        <section className="panel review-panel" aria-labelledby="review-title">
          <div className="section-heading">
            <ShieldCheck aria-hidden="true" />
            <h2 id="review-title">Human Review</h2>
          </div>
          <ReviewPanel
            selectedCandidate={selectedCandidate}
            reviewerId={reviewerId}
            setReviewerId={setReviewerId}
            notes={reviewNotes}
            setNotes={setReviewNotes}
            rejectReason={rejectReason}
            setRejectReason={setRejectReason}
            onAccept={() => void acceptSelectedCandidate()}
            onReject={() => void rejectSelectedCandidate()}
            loadingAction={reviewAction}
            response={reviewResponse}
            error={reviewError}
            publicMode={PUBLIC_MODE}
          />
        </section>
      </main>
    </div>
  );
}

function TaskOverview({
  task,
  selectedCandidate
}: {
  task: FormalizationTask;
  selectedCandidate: Candidate | null;
}) {
  const leanResult = selectedCandidate?.lean_check_result ?? task.lean_check_result;
  return (
    <div className="overview">
      <div className="metric-row">
        <Metric label="Task status" value={task.status} tone={statusTone(task.status)} />
        <Metric
          label="Validation"
          value={task.validation_verdict ?? selectedCandidate?.validation_verdict ?? "n/a"}
          tone={statusTone(task.validation_verdict ?? selectedCandidate?.validation_verdict)}
        />
        <Metric
          label="Score"
          value={formatScore(task.validation_score ?? selectedCandidate?.validation_score)}
        />
        <Metric
          label="Lean"
          value={leanStatus(leanResult)}
          tone={leanResult?.passed ? "pass" : leanResult ? "fail" : "neutral"}
        />
      </div>
      <div className="summary-grid">
        <InfoBlock title="Canonical English">
          <p>{task.canonical_english || "No canonical statement returned."}</p>
        </InfoBlock>
        <InfoBlock title="Errors">
          <ErrorList errors={task.errors ?? []} />
        </InfoBlock>
      </div>
      <TimingDiagnostics timings={task.timings ?? null} />
      <RawJson label="Raw task JSON" value={task} />
    </div>
  );
}

function TimingDiagnostics({ timings }: { timings: TimingTrace | null }) {
  const stages = timings?.stages ?? [];
  if (!timings || stages.length === 0) {
    return (
      <InfoBlock title="Timing diagnostics">
        <p>No timing trace returned.</p>
      </InfoBlock>
    );
  }

  const slowest = stages
    .filter((stage) => !stage.skipped)
    .reduce<TimingTrace["stages"][number] | null>((current, stage) => {
      if (!current || stage.duration_ms > current.duration_ms) {
        return stage;
      }
      return current;
    }, null);

  return (
    <InfoBlock title="Timing diagnostics">
      <div className="timing-summary">
        <Metric label="Total" value={formatDurationMs(timings.total_ms)} />
        <Metric
          label="Slowest stage"
          value={slowest ? `${stageLabel(slowest.name)} ${formatDurationMs(slowest.duration_ms)}` : "n/a"}
          tone="warn"
        />
      </div>
      <div className="timing-list">
        {stages.map((stage) => (
          <div
            className={`timing-row${stage.skipped ? " skipped" : ""}`}
            key={stage.name}
          >
            <span>{stageLabel(stage.name)}</span>
            <strong>{stage.skipped ? "skipped" : formatDurationMs(stage.duration_ms)}</strong>
          </div>
        ))}
      </div>
    </InfoBlock>
  );
}

function IntentSummary({ task }: { task: FormalizationTask }) {
  const intent = asRecord(task.normalized_intent);
  if (!intent) {
    return <EmptyState title="No normalized intent" body="The task did not return structured intent." />;
  }

  const variables = asArray(intent.variables);
  const assumptions = asArray(intent.assumptions);
  const formalChoices = asArray(intent.formal_choices);
  const ambiguities = asArray(intent.ambiguities);

  return (
    <div className="intent-content">
      <p className="section-note">LLM interpretation notes, not final checked Lean.</p>
      <dl className="definition-list">
        <div>
          <dt>Domain</dt>
          <dd>{displayValue(intent.domain)}</dd>
        </div>
        <div>
          <dt>Claim</dt>
          <dd>{displayValue(intent.claim)}</dd>
        </div>
        <div>
          <dt>Confidence</dt>
          <dd>{formatScore(asNumber(intent.confidence))}</dd>
        </div>
      </dl>

      <CompactList title="Variables" items={variables} />
      <CompactList title="Assumptions" items={assumptions} empty="No assumptions" />
      <CompactList title="Formal choices (not checked Lean code)" items={formalChoices} />
      <CompactList title="Ambiguities" items={ambiguities} empty="No ambiguities" />
      <RawJson label="Raw normalized intent" value={intent} />
    </div>
  );
}

function RetrievedCandidates({ candidates }: { candidates: RetrievedCandidate[] }) {
  if (candidates.length === 0) {
    return (
      <EmptyState
        title="No retrieval evidence"
        body="The pipeline can continue without matched trusted examples."
      />
    );
  }

  return (
    <div className="retrieval-list">
      {candidates.map((candidate, index) => (
        <article className="retrieval-item" key={`${candidate.source}-${candidate.name}-${index}`}>
          <div className="item-title-row">
            <div>
              <span className={`badge ${candidate.source === "trusted_db" ? "pass" : "neutral"}`}>
                {candidate.source ?? "unknown"}
              </span>
              <h3>{candidate.name || "Unnamed candidate"}</h3>
            </div>
            <span className="score">{formatScore(candidate.score)}</span>
          </div>
          <dl className="definition-list compact">
            <div>
              <dt>Import</dt>
              <dd>{candidate.import_module || "n/a"}</dd>
            </div>
            <div>
              <dt>Why</dt>
              <dd>{candidate.why_relevant || "No relevance note"}</dd>
            </div>
          </dl>
          {candidate.lean_type ? (
            <CopyableCodeBlock
              code={candidate.lean_type}
              label="Retrieved Lean snippet"
              small
            />
          ) : null}
          <RawJson label="Raw retrieval record" value={candidate} />
        </article>
      ))}
    </div>
  );
}

function CandidateList({
  candidates,
  selectedCandidateId,
  onSelect
}: {
  candidates: Candidate[];
  selectedCandidateId: string | null;
  onSelect: (candidateId: string) => void;
}) {
  if (candidates.length === 0) {
    return <EmptyState title="No candidates" body="Generated Lean candidates appear here." />;
  }

  return (
    <div className="candidate-list">
      {candidates.map((candidate) => (
        <button
          type="button"
          key={candidate.candidate_id}
          className={
            candidate.candidate_id === selectedCandidateId
              ? "candidate-row selected"
              : "candidate-row"
          }
          onClick={() => onSelect(candidate.candidate_id)}
        >
          <div>
            <strong>{candidate.theorem_name}</strong>
            <code>{shortId(candidate.candidate_id)}</code>
          </div>
          <div className="row-badges">
            <span className={`badge ${candidate.lean_check_result?.passed ? "pass" : "neutral"}`}>
              {leanStatus(candidate.lean_check_result)}
            </span>
            <span className={`badge ${statusTone(candidate.validation_verdict)}`}>
              {candidate.validation_verdict ?? "unvalidated"}
            </span>
          </div>
        </button>
      ))}
    </div>
  );
}

function CandidateDetail({
  candidate,
  task
}: {
  candidate: Candidate;
  task: FormalizationTask | null;
}) {
  const report = candidate.validation_report ?? task?.validation_report;
  return (
    <div className="candidate-detail">
      <div className="metric-row">
        <Metric label="Theorem" value={candidate.theorem_name} />
        <Metric
          label="Confidence"
          value={formatScore(candidate.confidence)}
        />
        <Metric
          label="Validation"
          value={candidate.validation_verdict ?? task?.validation_verdict ?? "n/a"}
          tone={statusTone(candidate.validation_verdict ?? task?.validation_verdict)}
        />
        <Metric
          label="Lean"
          value={leanStatus(candidate.lean_check_result ?? task?.lean_check_result)}
          tone={
            (candidate.lean_check_result ?? task?.lean_check_result)?.passed
              ? "pass"
              : "fail"
          }
        />
      </div>

      <InfoBlock title="Lean theorem">
        <CopyableCodeBlock code={candidate.lean_code} label="Checked Lean candidate" />
      </InfoBlock>

      <div className="summary-grid">
        <InfoBlock title="Formalization notes">
          <StringList items={candidate.formalization_notes ?? []} empty="No notes" />
        </InfoBlock>
        <InfoBlock title="Possible issues">
          <StringList items={candidate.possible_issues ?? []} empty="No issues reported" />
        </InfoBlock>
      </div>

      <LeanCheckSummary result={candidate.lean_check_result ?? task?.lean_check_result} />
      <ValidationReportSummary report={report} />
      <RawJson label="Raw candidate JSON" value={candidate} />
    </div>
  );
}

function LeanCheckSummary({ result }: { result?: unknown }) {
  const record = asRecord(result);
  if (!record) {
    return <InfoBlock title="Lean check"><p>No Lean check result.</p></InfoBlock>;
  }

  return (
    <InfoBlock title="Lean check">
      <dl className="definition-list compact">
        <div>
          <dt>Status</dt>
          <dd>
            <span className={`badge ${record.passed ? "pass" : "fail"}`}>
              {leanStatus(record)}
            </span>
          </dd>
        </div>
        <div>
          <dt>Passed</dt>
          <dd>{record.passed === true ? "true" : "false"}</dd>
        </div>
        <div>
          <dt>Message</dt>
          <dd>{displayValue(record.message)}</dd>
        </div>
      </dl>
      {record.stderr ? <pre className="code-block small">{String(record.stderr)}</pre> : null}
      <RawJson label="Raw Lean check" value={record} />
    </InfoBlock>
  );
}

function ValidationReportSummary({ report }: { report?: unknown }) {
  const record = asRecord(report);
  if (!record) {
    return <InfoBlock title="Validation report"><p>No validation report.</p></InfoBlock>;
  }

  const hardGates = asRecord(record.hard_gates);
  const roundtrip = asRecord(record.roundtrip);
  const critic = asRecord(record.critic);
  const scoring = asRecord(record.scoring);
  const warnings = stringItems(record.warnings);
  const drifts = asArray(record.detected_drifts);

  return (
    <InfoBlock title="Validation report">
      <div className="validation-grid">
        <ReportCell
          label="Hard gates"
          value={hardGates?.passed === true ? "Passed" : "Failed"}
          tone={hardGates?.passed === true ? "pass" : "fail"}
        />
        <ReportCell
          label="Round-trip"
          value={displayValue(roundtrip?.verdict ?? roundtrip?.status)}
          tone={roundtrip?.verdict === "PASS" ? "pass" : "neutral"}
        />
        <ReportCell
          label="Critic"
          value={displayValue(critic?.verdict ?? critic?.status)}
          tone={critic?.verdict === "PASS" ? "pass" : critic?.verdict === "FAIL" ? "fail" : "neutral"}
        />
        <ReportCell
          label="Normalized score"
          value={formatScore(asNumber(scoring?.normalized_score))}
        />
      </div>

      {roundtrip?.backtranslation ? (
        <div className="report-note">
          <strong>Backtranslation</strong>
          <p>{String(roundtrip.backtranslation)}</p>
        </div>
      ) : null}

      <div className="summary-grid">
        <InfoBlock title="Warnings">
          <StringList items={warnings} empty="No warnings" />
        </InfoBlock>
        <InfoBlock title="Detected drift">
          <CompactList items={drifts} empty="No detected drift" />
        </InfoBlock>
      </div>
      <RawJson label="Raw validation report" value={record} />
    </InfoBlock>
  );
}

function ReviewPanel({
  selectedCandidate,
  reviewerId,
  setReviewerId,
  notes,
  setNotes,
  rejectReason,
  setRejectReason,
  onAccept,
  onReject,
  loadingAction,
  response,
  error,
  publicMode
}: {
  selectedCandidate: Candidate | null;
  reviewerId: string;
  setReviewerId: (value: string) => void;
  notes: string;
  setNotes: (value: string) => void;
  rejectReason: string;
  setRejectReason: (value: string) => void;
  onAccept: () => void;
  onReject: () => void;
  loadingAction: "accept" | "reject" | null;
  response: ReviewResponse | null;
  error: AppError | null;
  publicMode: boolean;
}) {
  if (publicMode) {
    return (
      <div className="review-content">
        {selectedCandidate ? (
          <p className="selected-line">
            Selected <strong>{selectedCandidate.theorem_name}</strong>{" "}
            <code>{shortId(selectedCandidate.candidate_id)}</code>
          </p>
        ) : (
          <EmptyState title="No candidate selected" body="Select a candidate to inspect." />
        )}
        <p className="section-note">
          Operator review controls are hidden in public mode. Trusted writes
          still require the backend human review accept path.
        </p>
      </div>
    );
  }

  const canReview = Boolean(selectedCandidate);
  const isLoading = loadingAction !== null;
  const canAccept = canReview && reviewerId.trim().length > 0 && !isLoading;
  const canReject = canAccept && rejectReason.trim().length > 0;

  return (
    <div className="review-content">
      {selectedCandidate ? (
        <p className="selected-line">
          Selected <strong>{selectedCandidate.theorem_name}</strong>{" "}
          <code>{shortId(selectedCandidate.candidate_id)}</code>
        </p>
      ) : (
        <EmptyState title="No candidate selected" body="Select a candidate before review." />
      )}

      <label className="stacked-field">
        <span>Reviewer</span>
        <input
          value={reviewerId}
          onChange={(event) => setReviewerId(event.target.value)}
          disabled={!canReview}
        />
      </label>

      <label className="stacked-field">
        <span>Accept notes</span>
        <textarea
          value={notes}
          onChange={(event) => setNotes(event.target.value)}
          rows={3}
          disabled={!canReview}
        />
      </label>
      <button className="success-button" type="button" onClick={onAccept} disabled={!canAccept}>
        {loadingAction === "accept" ? (
          <Loader2 className="spin" aria-hidden="true" />
        ) : (
          <CheckCircle2 aria-hidden="true" />
        )}
        {loadingAction === "accept" ? "Accepting" : "Accept"}
      </button>

      <label className="stacked-field">
        <span>Reject reason</span>
        <textarea
          value={rejectReason}
          onChange={(event) => setRejectReason(event.target.value)}
          rows={3}
          disabled={!canReview}
        />
      </label>
      <button className="danger-button" type="button" onClick={onReject} disabled={!canReject}>
        {loadingAction === "reject" ? (
          <Loader2 className="spin" aria-hidden="true" />
        ) : (
          <XCircle aria-hidden="true" />
        )}
        {loadingAction === "reject" ? "Rejecting" : "Reject"}
      </button>

      {error ? <ErrorNotice error={error} /> : null}
      {response ? (
        <div className="review-response">
          <div className="review-response-heading">
            <span className={`badge ${response.decision === "ACCEPTED" ? "pass" : "fail"}`}>
              {response.decision}
            </span>
            <strong>Review submitted</strong>
          </div>
          <dl className="definition-list compact">
            <div>
              <dt>Task status</dt>
              <dd>{response.task_status}</dd>
            </div>
            <div>
              <dt>Review id</dt>
              <dd>
                <code>{shortId(response.review_id)}</code>
              </dd>
            </div>
            <div>
              <dt>Trusted id</dt>
              <dd>
                {response.accepted_formalization_id ? (
                  <code>{shortId(response.accepted_formalization_id)}</code>
                ) : (
                  "n/a"
                )}
              </dd>
            </div>
          </dl>
          <RawJson label="Raw review response" value={response} />
        </div>
      ) : null}
    </div>
  );
}

function CopyableCodeBlock({
  code,
  label,
  small = false
}: {
  code: string;
  label: string;
  small?: boolean;
}) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "error">("idle");

  async function handleCopy() {
    const copied = await copyText(code);
    setCopyState(copied ? "copied" : "error");
    window.setTimeout(() => setCopyState("idle"), 1600);
  }

  const copyLabel =
    copyState === "copied" ? "Copied" : copyState === "error" ? "Copy failed" : "Copy";

  return (
    <div className="copyable-code">
      <div className="copyable-code-header">
        <span>{label}</span>
        <button
          className="text-button copy-button"
          type="button"
          onClick={() => void handleCopy()}
          aria-label={`Copy ${label}`}
        >
          <Copy aria-hidden="true" />
          {copyLabel}
        </button>
      </div>
      <pre className={`code-block${small ? " small" : ""}`}>{code}</pre>
    </div>
  );
}

function StatusPill({
  state,
  label,
  value
}: {
  state: HealthState["state"];
  label: string;
  value: string;
}) {
  const tone = state === "success" ? "pass" : state === "error" ? "fail" : "neutral";
  return (
    <div className={`status-pill ${tone}`}>
      {state === "loading" ? (
        <Loader2 className="spin" aria-hidden="true" />
      ) : state === "success" ? (
        <CheckCircle2 aria-hidden="true" />
      ) : state === "error" ? (
        <AlertCircle aria-hidden="true" />
      ) : (
        <Activity aria-hidden="true" />
      )}
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function Metric({
  label,
  value,
  tone = "neutral"
}: {
  label: string;
  value: ReactNode;
  tone?: string;
}) {
  return (
    <div className={`metric ${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function ReportCell({
  label,
  value,
  tone = "neutral"
}: {
  label: string;
  value: string;
  tone?: string;
}) {
  return (
    <div className={`report-cell ${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function InfoBlock({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="info-block">
      <h3>{title}</h3>
      {children}
    </section>
  );
}

function EmptyState({
  icon,
  title,
  body
}: {
  icon?: ReactNode;
  title: string;
  body: string;
}) {
  return (
    <div className="empty-state">
      {icon}
      <strong>{title}</strong>
      <p>{body}</p>
    </div>
  );
}

function ErrorNotice({ error }: { error: AppError }) {
  let hint: string | null = null;
  if (error.status === 401 || error.status === 403) {
    hint = PUBLIC_MODE
      ? "The server is configured to require a product API key. Public deployments should set AI4MATH_REQUIRE_API_KEY=false."
      : "Check the product API key for protected backend endpoints.";
  } else if (error.status === 429) {
    hint = `Rate limit exceeded${error.retryAfter ? `; retry after ${error.retryAfter}s` : ""}. Try again later.`;
  }

  return (
    <div className="error-notice" role="alert">
      <AlertCircle aria-hidden="true" />
      <div>
        <strong>{error.message}</strong>
        {hint ? <p>{hint}</p> : null}
        {error.body !== undefined ? <RawJson label="Error response" value={error.body} /> : null}
      </div>
    </div>
  );
}

function ErrorList({ errors }: { errors: unknown[] }) {
  if (errors.length === 0) {
    return <p>No pipeline errors.</p>;
  }
  return (
    <ul className="plain-list">
      {errors.map((error, index) => {
        const record = asRecord(error);
        const providerMessage = providerErrorMessage(record);
        return (
          <li key={index}>
            <strong>{displayValue(record?.stage ?? "error")}</strong>:{" "}
            {displayValue(record?.message ?? error)}
            {providerMessage ? <p className="error-hint">{providerMessage}</p> : null}
            {record ? <ErrorMetadata error={record} /> : null}
          </li>
        );
      })}
    </ul>
  );
}

function ErrorMetadata({ error }: { error: Record<string, unknown> }) {
  const details = asRecord(error.details);
  const errorType = error.error_type ?? details?.provider_error_type ?? details?.error_type;
  const statusCode = details?.provider_status_code;
  const providerCode = details?.provider_error_code;
  if (!errorType && !statusCode && !providerCode) {
    return null;
  }

  return (
    <dl className="definition-list compact error-metadata">
      {errorType ? (
        <div>
          <dt>Type</dt>
          <dd>{displayValue(errorType)}</dd>
        </div>
      ) : null}
      {statusCode ? (
        <div>
          <dt>Provider status</dt>
          <dd>{displayValue(statusCode)}</dd>
        </div>
      ) : null}
      {providerCode ? (
        <div>
          <dt>Provider code</dt>
          <dd>{displayValue(providerCode)}</dd>
        </div>
      ) : null}
    </dl>
  );
}

function CompactList({
  title,
  items,
  empty = "No items"
}: {
  title?: string;
  items: unknown[];
  empty?: string;
}) {
  const content =
    items.length === 0 ? (
      <p>{empty}</p>
    ) : (
      <ul className="plain-list">
        {items.map((item, index) => (
          <li key={index}>{renderCompactValue(item)}</li>
        ))}
      </ul>
    );
  if (!title) {
    return content;
  }
  return (
    <InfoBlock title={title}>
      {content}
    </InfoBlock>
  );
}

function StringList({ items, empty }: { items: string[]; empty: string }) {
  if (items.length === 0) {
    return <p>{empty}</p>;
  }
  return (
    <ul className="plain-list">
      {items.map((item, index) => (
        <li key={index}>{item}</li>
      ))}
    </ul>
  );
}

function RawJson({ label, value }: { label: string; value: unknown }) {
  return (
    <details className="raw-json">
      <summary>{label}</summary>
      <pre>{JSON.stringify(value, null, 2)}</pre>
    </details>
  );
}

async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall back to the legacy path below.
    }
  }

  try {
    const textArea = document.createElement("textarea");
    textArea.value = text;
    textArea.setAttribute("readonly", "true");
    textArea.style.position = "fixed";
    textArea.style.left = "-9999px";
    document.body.appendChild(textArea);
    textArea.select();
    const copied = document.execCommand("copy");
    document.body.removeChild(textArea);
    return copied;
  } catch {
    return false;
  }
}

function useStoredString(
  key: string,
  fallback: string,
  options: { persist?: boolean } = {}
) {
  const persist = options.persist ?? true;
  const [value, setValue] = useState(() => {
    if (!persist) {
      return fallback;
    }
    try {
      return window.localStorage.getItem(key) ?? fallback;
    } catch {
      return fallback;
    }
  });

  const update = (nextValue: string) => {
    setValue(nextValue);
    if (!persist) {
      return;
    }
    try {
      if (nextValue) {
        window.localStorage.setItem(key, nextValue);
      } else {
        window.localStorage.removeItem(key);
      }
    } catch {
      // Local storage is optional; API calls use in-memory state regardless.
    }
  };

  return [value, update] as const;
}

function envFlag(value: unknown): boolean {
  return ["1", "true", "yes", "on"].includes(String(value ?? "").trim().toLowerCase());
}

function toAppError(error: unknown): AppError {
  if (error instanceof ApiError) {
    const responseBody = asRecord(error.responseBody);
    const detail = responseBody?.detail;
    const isQueueFull =
      typeof detail === "string" &&
      detail.toLowerCase().includes("formalization queue is full");
    return {
      message: isQueueFull
        ? "The formalization queue is full. Please try again later."
        : error.message,
      status: error.status,
      retryAfter: error.retryAfter,
      body: error.responseBody
    };
  }
  return {
    message: error instanceof Error ? error.message : "Unexpected error",
    status: null,
    retryAfter: null
  };
}

function toPollingError(error: unknown): AppError {
  const appError = toAppError(error);
  return {
    ...appError,
    message: `Polling failed; manual refresh is available. ${appError.message}`
  };
}

function providerErrorMessage(error: Record<string, unknown> | null): string | null {
  if (!error) {
    return null;
  }
  const details = asRecord(error.details);
  const errorType = String(
    error.error_type ?? details?.provider_error_type ?? details?.error_type ?? ""
  );

  switch (errorType) {
    case "provider_quota_exceeded":
      return "Provider quota or rate limit was reached. The deployment is working, but the upstream LLM provider rejected the request. Try again later or rotate the server-side provider key.";
    case "provider_rate_limited":
      return "Provider quota or rate limit was reached. The deployment is working, but the upstream LLM provider rejected the request. Try again later.";
    case "provider_auth_error":
      return "The server-side LLM provider credential or provider configuration is invalid. Public users do not need to enter a provider key.";
    case "provider_timeout":
      return "The upstream LLM provider timed out before returning a candidate. This is separate from Lean checking and theorem validation.";
    case "provider_network_error":
      return "The backend could not reach the upstream LLM provider. This is a provider network path issue, not a Lean or theorem validation failure.";
    case "provider_bad_response":
      return "The upstream LLM provider returned an invalid or malformed response, so no Lean candidate was produced.";
    case "provider_unknown_error":
      return "The upstream LLM provider failed before producing a Lean candidate.";
    default:
      return null;
  }
}

function clampMaxCandidates(value: number) {
  if (!Number.isFinite(value)) {
    return 1;
  }
  return Math.min(10, Math.max(1, Math.round(value)));
}

function shortId(value: string) {
  if (value.length <= 12) {
    return value;
  }
  return `${value.slice(0, 8)}...${value.slice(-4)}`;
}

function leanStatus(result?: unknown) {
  const record = asRecord(result);
  if (!record) {
    return "not_run";
  }
  return displayValue(record.classification ?? record.status ?? record.message ?? "unknown");
}

function statusTone(status?: unknown) {
  const value = String(status ?? "").toUpperCase();
  if (["PASS_WITH_SORRY", "HIGH_CONFIDENCE", "HUMAN_ACCEPTED"].includes(value)) {
    return "pass";
  }
  if (["REJECTED", "FAIL", "FAILED", "TIMEOUT", "SYNTAX_ERROR"].includes(value)) {
    return "fail";
  }
  if (["HUMAN_REVIEW", "NEEDS_REPAIR"].includes(value)) {
    return "warn";
  }
  return "neutral";
}

function isInProgressStatus(status?: unknown) {
  return IN_PROGRESS_TASK_STATUSES.has(normalizedStatus(status));
}

function isTerminalStatus(status?: unknown) {
  return TERMINAL_TASK_STATUSES.has(normalizedStatus(status));
}

function normalizedStatus(status?: unknown) {
  return String(status ?? "").toUpperCase();
}

function formatScore(value?: number | null) {
  if (typeof value !== "number" || Number.isNaN(value)) {
    return "n/a";
  }
  return value <= 1 ? value.toFixed(3) : value.toFixed(1);
}

function formatDurationMs(value?: number | null) {
  if (typeof value !== "number" || Number.isNaN(value)) {
    return "n/a";
  }
  if (value >= 1000) {
    return `${(value / 1000).toFixed(value >= 10000 ? 1 : 2)}s`;
  }
  return `${Math.round(value)}ms`;
}

function stageLabel(value: string) {
  return value
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return null;
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" ? value : null;
}

function stringItems(value: unknown): string[] {
  return asArray(value).map((item) => displayValue(item));
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined || value === "") {
    return "n/a";
  }
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return JSON.stringify(value);
}

function renderCompactValue(value: unknown): ReactNode {
  const record = asRecord(value);
  if (!record) {
    return displayValue(value);
  }
  const preferredKeys = ["name", "type", "role", "message", "category", "severity"];
  const parts = preferredKeys
    .filter((key) => record[key] !== undefined)
    .map((key) => `${key}: ${displayValue(record[key])}`);
  if (parts.length > 0) {
    return parts.join("; ");
  }
  return JSON.stringify(value);
}

export default App;
