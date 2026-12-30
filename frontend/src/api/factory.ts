/**
 * CerebrumDev factory console API client.
 * Real backend only: per-account login tokens (cdt_...), SSE chat,
 * product design state, product package export, billing status.
 */

import floorActionSpec from './floor_actions.json'

const API_BASE =
  (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, '') || ''

const STORAGE_PREFIX = 'cerebrum.factory.'
const EMAIL_KEY = STORAGE_PREFIX + 'email'
/**
 * Remember-me keeps only the email for the next visit. A password is never
 * written to browser storage: the browser's own password manager offers it
 * through the field's autocomplete hint (see secretFields.ts).
 */
const REMEMBER_KEY = STORAGE_PREFIX + 'remember'
const LEGACY_TOKEN_KEY = 'cerebrum.factory.token'

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
    this.name = 'ApiError'
  }
}

/** 403 from credential-gated routes when ACCOUNTS_REQUIRE_VERIFIED_EMAIL=1. */
export function isEmailNotVerifiedError(err: unknown): boolean {
  if (!(err instanceof ApiError) || err.status !== 403) return false
  return err.message === 'email_not_verified' || err.message.includes('email_not_verified')
}

/**
 * Boot must open Sign in — not "Factory unreachable".
 * /v1/auth/me returns 401 when there is no user session. Older builds (and
 * ALLOW_ANONYMOUS_DEV + `_require_user`) answered 403 with a credential
 * detail; treat that the same so a cold visit never looks like a dead API.
 */
export function isUnauthenticatedError(err: unknown): boolean {
  if (!(err instanceof ApiError)) return false
  if (err.status === 401) return true
  if (err.status !== 403 || isEmailNotVerifiedError(err)) return false
  return /requires an account credential|invalid or missing api key/i.test(err.message)
}

/** Optional Cerebrum-Blocks store: 503 must not look like a dead Factory. */
export function isDomainStoreUnreachable(err: unknown): boolean {
  if (!(err instanceof ApiError) || err.status !== 503) return false
  return /domain store unreachable/i.test(err.message)
}

/**
 * Browser/network races ("Failed to fetch") — not an HTTP status.
 * First paint after a cold HTML load hits these intermittently; a 401/403/5xx
 * is a real API answer and is not a race.
 */
export function isTransientNetworkError(err: unknown): boolean {
  if (err instanceof ApiError) return false
  if (typeof err === 'object' && err && (err as { name?: string }).name === 'AbortError') {
    return false
  }
  if (err instanceof TypeError) return true
  if (err instanceof Error) {
    return /failed to fetch|networkerror|network request failed|load failed/i.test(err.message)
  }
  return false
}

/** Cold-load races: browser fetch failure or a proxy/gateway 5xx after retries. */
export function isTransientBootError(err: unknown): boolean {
  if (isTransientNetworkError(err)) return true
  return err instanceof ApiError && (err.status === 502 || err.status === 503 || err.status === 504)
}

function isRetryableFetch(method: string, err: unknown): boolean {
  if (isTransientNetworkError(err)) return true
  if (
    err instanceof ApiError &&
    (err.status === 502 || err.status === 503 || err.status === 504) &&
    (method === 'GET' || method === 'HEAD')
  ) {
    return true
  }
  return false
}

/** Two retries after the first attempt. Tests use 0ms so suites stay fast. */
const RETRY_DELAYS_MS = import.meta.env.MODE === 'test' ? [0, 0] : [200, 600]

export function getEmail(): string | null {
  return localStorage.getItem(EMAIL_KEY)
}
/** True when the user asked this browser to keep their email after sign-out. */
export function isLoginRemembered(): boolean {
  return localStorage.getItem(REMEMBER_KEY) === '1' && Boolean(getEmail())
}
export function getLoginToken(): string | null {
  const raw = localStorage.getItem(LEGACY_TOKEN_KEY)
  return raw && raw.startsWith('cdt_') ? raw : null
}

/**
 * The operator-set support/legal contact, read from the public ``/version``
 * endpoint (which serves the backend ``SUPPORT_EMAIL`` constant). Never
 * hardcoded in the UI: it resolves at run time and falls back to null when
 * the endpoint is unreachable.
 */
export async function getSupportEmail(): Promise<string | null> {
  try {
    const res = await fetch(`${API_BASE}/version`)
    if (!res.ok) return null
    const data = (await res.json()) as { support_email?: unknown }
    return typeof data.support_email === 'string' && data.support_email.trim()
      ? data.support_email.trim()
      : null
  } catch {
    return null
  }
}

/**
 * Persist display email and optional ``cdt_`` login token.
 * Cookie (SameSite=None; Secure) is primary; storing the token lets fetch
 * send ``Authorization: Bearer`` when the cookie is absent. Pass the token
 * from login/register; omit it on boot ``me()`` so a Bearer backup remains.
 */
export function setSession(email: string, loginToken?: string): void {
  localStorage.setItem(EMAIL_KEY, email)
  if (typeof loginToken === 'string') {
    if (loginToken.startsWith('cdt_')) {
      localStorage.setItem(LEGACY_TOKEN_KEY, loginToken)
    } else {
      localStorage.removeItem(LEGACY_TOKEN_KEY)
    }
  }
}
/** Keep the email (never the password) for the next visit. */
export function rememberLogin(email: string): void {
  localStorage.setItem(EMAIL_KEY, email)
  localStorage.setItem(REMEMBER_KEY, '1')
}
/** Forget the remembered email. Does not touch the HttpOnly session cookie. */
export function forgetRememberedLogin(): void {
  localStorage.removeItem(EMAIL_KEY)
  localStorage.removeItem(REMEMBER_KEY)
}
export function clearSession(): void {
  localStorage.removeItem(LEGACY_TOKEN_KEY)
  if (localStorage.getItem(REMEMBER_KEY) !== '1') {
    localStorage.removeItem(EMAIL_KEY)
  }
}

/** Drop the display email and ask the API to clear the HttpOnly cookie. */
export async function signOut(): Promise<void> {
  clearSession()
  try {
    await auth.logout()
  } catch {
    /* cookie may already be gone */
  }
}

function authHeaders(contentTypeJson = true): Record<string, string> {
  const headers: Record<string, string> = {}
  if (contentTypeJson) headers['Content-Type'] = 'application/json'
  const token = getLoginToken()
  if (token) headers.Authorization = `Bearer ${token}`
  return headers
}

async function reqOnce<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers = authHeaders()
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    credentials: 'include',
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  const text = await res.text()
  let data: unknown
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = { raw: text }
  }
  if (!res.ok) {
    const d = data as { detail?: unknown; error?: unknown } | null
    const msg = d?.detail ?? d?.error ?? res.statusText
    throw new ApiError(res.status, typeof msg === 'string' ? msg : JSON.stringify(msg))
  }
  return data as T
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  let last: unknown
  const attempts = RETRY_DELAYS_MS.length + 1
  for (let i = 0; i < attempts; i++) {
    try {
      return await reqOnce<T>(method, path, body)
    } catch (e) {
      last = e
      if (i === attempts - 1 || !isRetryableFetch(method, e)) throw e
      const wait = RETRY_DELAYS_MS[i] ?? 0
      if (wait > 0) await new Promise((r) => setTimeout(r, wait))
    }
  }
  throw last
}

// --- Auth ------------------------------------------------------------------

export interface VerificationInfo {
  mode?: string
  email_sent?: boolean
  note?: string
  dev_verification_token?: string
}
export interface LoginResponse {
  login_token: string
  email_verified?: boolean
}
export interface RegisterResponse extends LoginResponse {
  account_id?: string
  email_verified?: boolean
  verification?: VerificationInfo
}
export interface ResendVerificationResponse {
  ok?: boolean
  already_verified?: boolean
  email?: string
  email_verified?: boolean
  verification?: VerificationInfo
}
export interface ForgotResponse {
  ok?: boolean
  message?: string
  note?: string
  dev_reset_token?: string
}
export interface AccountInfo {
  email?: string
  account_id?: string
  email_verified?: boolean
  created_at?: string
  [k: string]: unknown
}

export const auth = {
  register: (email: string, password: string) =>
    req<RegisterResponse>('POST', '/v1/auth/register', { email, password }),
  login: (email: string, password: string) =>
    req<LoginResponse>('POST', '/v1/auth/login', { email, password }),
  logout: () => req<{ ok?: boolean }>('POST', '/v1/auth/logout'),
  me: () => req<AccountInfo>('GET', '/v1/auth/me'),
  forgotPassword: (email: string) =>
    req<ForgotResponse>('POST', '/v1/auth/forgot-password', { email }),
  resetPassword: (token: string, newPassword: string) =>
    req<{ ok?: boolean; message?: string }>('POST', '/v1/auth/reset-password', {
      token,
      new_password: newPassword,
    }),
  changePassword: (currentPassword: string, newPassword: string) =>
    req<{ ok?: boolean; message?: string }>('POST', '/v1/auth/change-password', {
      current_password: currentPassword,
      new_password: newPassword,
    }),
  verifyEmail: (token: string) =>
    req<{ ok?: boolean; email_verified?: boolean }>('POST', '/v1/auth/verify-email', { token }),
  resendVerification: () =>
    req<ResendVerificationResponse>('POST', '/v1/auth/resend-verification', {}),
}

// --- Sessions ---------------------------------------------------------------

export interface SessionInfo {
  session_id: string
  /** Product name once drafted, else the user's first real message. */
  title?: string
  stage?: 'empty' | 'talking' | 'blueprint' | 'build'
  updated_at?: string | null
  [k: string]: unknown
}

export const sessions = {
  create: () => req<SessionInfo>('POST', '/v1/sessions/', {}),
  list: () => req<SessionInfo[] | { sessions?: SessionInfo[] }>('GET', '/v1/sessions/'),
  /** Deletes the session for good: chat, uploads and its generated workspace. */
  remove: (sid: string) => req<{ ok: boolean }>('DELETE', `/v1/sessions/${sid}`),
  /** The full session state. The Floor reads chat_history from it so the
   *  pre-build conversation survives a reload instead of being replaced
   *  by two synthetic bubbles. */
  state: (sid: string) =>
    req<{ chat_history?: { role: string; content: string }[] }>('GET', `/v1/sessions/${sid}`),
}

export interface ChatEvent {
  event: string
  data: unknown
}

/** Every action a Floor control can send. ONE committed spec, exported from
 *  the backend (app.factory.floor_actions) and shared with the browser e2e and
 *  scripts/post_deploy_smoke.py; a backend test fails if it drifts. The
 *  Factory never decides an action from the words in the message. */
export type FloorAction = keyof typeof floorActionSpec.actions

/** The build levels the user can choose (ProductBlueprint.build_level), from
 *  the same spec's ``set_build_level`` value set. There is no default. */
export const BUILD_LEVELS: readonly string[] = floorActionSpec.actions.set_build_level.value.one_of

/** One plain sentence per build level, from the same spec (the server puts
 *  it together from the level's own bar). */
export const BUILD_LEVEL_SENTENCES: Readonly<Record<string, string>> =
  floorActionSpec.actions.set_build_level.value.sentences

/** The user's typed intake as the server holds it: what they declared, and
 *  what the chat PROPOSED from their answer (stored only on Confirm). */
export interface IntakeFields {
  vertical?: string | null
  country?: string | null
  currency?: string | null
  build_level?: string | null
}

export interface IntakeState {
  declared: IntakeFields
  proposal: IntakeFields | null
  /** True after "Continue with new answers" on a FAILED build: Confirm
   *  resumes the platform's own branch. */
  reopened?: boolean
}

export interface TypedFloorAction {
  action: FloorAction
  value?: string
}

export async function chatStream(
  sessionId: string,
  message: string,
  onEvent: (ev: ChatEvent) => void,
  vertical?: string | null,
  locale?: DeclaredLocale | null,
  typed?: TypedFloorAction | null,
  buildLevel?: string | null,
): Promise<void> {
  // The vertical, country, currency and build level travel as their own typed fields,
  // never inside the message: the user types them on the Floor and the
  // Factory never infers them.
  const body: {
    message: string
    vertical?: string
    country?: string
    currency?: string
    build_level?: string
    action?: FloorAction
    value?: string
  } = { message }
  if (typed) {
    body.action = typed.action
    if (typed.value !== undefined) body.value = typed.value
  }
  if (vertical !== undefined && vertical !== null) body.vertical = vertical
  if (locale) {
    body.country = locale.country
    body.currency = locale.currency
  }
  if (buildLevel) body.build_level = buildLevel
  const res = await fetch(`${API_BASE}/v1/sessions/${sessionId}/chat`, {
    method: 'POST',
    headers: authHeaders(),
    credentials: 'include',
    body: JSON.stringify(body),
  })
  if (!res.ok || !res.body) {
    const txt = await res.text().catch(() => '')
    throw new ApiError(res.status, txt || `chat failed (${res.status})`)
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let idx: number
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, idx)
      buf = buf.slice(idx + 2)
      const lines = block
        .split('\n')
        .map((l) => l.trimEnd())
        .filter(Boolean)
      let event = 'message'
      let data: unknown = ''
      for (const l of lines) {
        if (l.startsWith('event:')) {
          event = l.slice(6).trim()
        } else if (l.startsWith('data:')) {
          const raw = l.slice(5).trim()
          try {
            data = JSON.parse(raw)
          } catch {
            data = raw
          }
        }
      }
      onEvent({ event, data })
    }
  }
}

export function chatEventText(ev: ChatEvent): string | null {
  const textEvents = ['message', 'token', 'delta', 'text', 'chunk', 'content']
  if (!textEvents.includes(ev.event)) return null
  if (typeof ev.data === 'string') return ev.data
  const d = ev.data as Record<string, unknown> | null
  if (d && typeof d === 'object') {
    for (const k of ['token', 'text', 'delta', 'content', 'message']) {
      if (typeof d[k] === 'string') return d[k] as string
    }
  }
  return null
}

/**
 * The golden match OFFERED on a draft (H1, F-4). It is an OFFER, never a
 * substitution: the base blueprint stays the user's own draft.
 */
export interface GoldenSuggestion {
  golden_id: string
  golden_name: string
  overlap: number
  drafting_mode: string
  label: string
}

/** The flow chat's brief (step 1), as the chat drafts it and the build stores it. */
export interface FlowChatBrief {
  level?: string
  answers?: { question_id?: string; text?: string }[]
  features?: { turn_index?: number; text?: string }[]
  out_of_scope?: { turn_index?: number; text?: string }[]
  text?: string
}

/** One step entry of the flow run record (docs/FLOW_RUN.json). */
export interface FlowStepEntry {
  step: number
  status: string
  files?: { file: string; sha256: string }[]
}

/** How a flow run ended (backend flow_status_facts.stop_record). */
export interface FlowStop {
  kind: string
  step: string
  step_index: number
  steps_total: number
  steps_done: number
  fix_rounds: number
  blocked_reason?: string | null
  failed_checks?: string[]
  /** The facts of the last round of a run that ended not_built (that kind only). */
  build_reasons?: string[]
  error_class?: string | null
  technical?: { code?: string; reason_chain?: string[]; message?: string }
}

/** One failure a step-8 receipt names. */
export interface FlowQaRow {
  seat: 'tester' | 'grader' | string
  item_id: string
  text: string
  evidence: string
}

/** The Architect's order (docs/ARCHITECT_ORDER.json). */
export interface FlowOrder {
  level: string
  product_name: string
  summary?: string
  capabilities: {
    id: string
    description: string
    requirements?: string[]
    origin: 'user' | 'architect' | string
    blocks?: { block_id: string; usage: 'whole' | 'partial' | 'none' | string; suggestion?: string }[]
  }[]
  unassigned_requirements?: string[]
  out_of_scope?: string[]
}

/** One Store gate check. */
export interface FlowGateCheck {
  check: string
  state: string
  reasons?: string[]
  advisory?: string[]
}

type TriedCount = { held: number; failed: number; not_run: number }

export type FlowQuality = {
  seconds: number | null
  limit_s: number | null
  routes: TriedCount
  stories: TriedCount
  sent_at_once: TriedCount
  untried: { id: string; line: string; why: string; safety: boolean }[]
  /** Whether the Architect said which rules guard people, money or somebody else's data. */
  safety_named: boolean
}

/** Flow-engine status (the new engine's real vocabulary, ruling 1, plus the
 *  build screen's facts read off the engine's files: flow_status_facts). */
export interface FlowStatus {
  ok: boolean
  project_id?: string | null
  build_id?: string
  outcome: string
  level?: string | null
  current_step?: number | null
  steps?: FlowStepEntry[]
  blocked_reason?: string | null
  restart_suggestion?: string | null
  qa_round?: { round?: number; tester?: string | null; grader?: string | null; status?: string | null } | null
  gate?: { status?: string | null; checks?: FlowGateCheck[] } | null
  receipts?: Record<string, string>
  error?: { error?: string; message?: string } | null
  artifact_link?: string | null
  running_step?: number | null
  steps_done?: number
  steps_total?: number
  started_at?: string | null
  step_started_at?: string | null
  last_event_at?: string | null
  deadline?: BuildDeadline | null
  stop?: FlowStop | null
  hold_reasons?: string[]
  /** The facts of the last round of a run that ended not_built; empty otherwise. */
  build_reasons?: string[]
  qa_findings?: {
    tester: { status: string; reason: string }
    grader: { status: string; reason: string }
    rows: FlowQaRow[]
    /** What the Grader saw beside his list: shown, fails nothing. */
    notes?: string[]
  } | null
  /** What was tried of the product in its last round, what was not (safety rules first), and the time. */
  quality?: FlowQuality | null
  /** What a finished platform may be called, with all that was not proven of it. */
  label?: {
    text: string
    not_proven: string[]
    inspected: string
    /** Safety rules nobody tried: each stands until its owner accepts it. */
    blocked?: { id: string; line: string; why: string }[]
  } | null
  /** Where the finished product was saved on GitHub, or why it was not. */
  saved?: { saved: boolean; url?: string; why?: string } | null
  qa_budget?: number
  plan_review?: {
    decision: string
    blocked_reason?: string | null
    rounds: number
    budget: number
    feedback_rounds: number
    findings: { round: number; check: string; section: string; says: string }[]
    /** The Architect's advice on the coder, for the user. */
    advice?: string[]
  } | null
  build_receipt?: {
    status: string
    round: number
    files_written: number
    manifest_missing: string[]
    environment_missing: string[]
  } | null
  boot?: { booted: boolean; host: string; health: string; output_tail: string } | null
  activity_log?: BuildActivityLine[]
  order?: FlowOrder | null
  chat_brief?: FlowChatBrief | null
  product_name?: string | null
  /** The actions the server accepts now (check_again, start_over, ...). */
  actions?: string[]
  unreadable?: string[]
}

export interface ProductDesign {
  session_id?: string
  mode?: string
  brief?: string | null
  blueprint?: Record<string, unknown> | null
  blueprint_yaml?: string | null
  plan?: Record<string, unknown> | null
  intake_blueprint?: Record<string, unknown> | null
  blueprint_approved?: boolean
  brief_lint?: Record<string, unknown> | null
  /**
   * The golden OFFER surfaced on the draft (H1, F-4): the user's draft stays
   * the base and a matching golden is offered as accept/decline, never swapped
   * in. None below the overlap threshold / on no match.
   */
  golden_suggestion?: GoldenSuggestion | null
  /** The build engine selected by the server (flow | runner). */
  build_engine?: string
  /** The flow engine's build levels (prototype | pilot | production). */
  build_levels?: string[] | null
  generation?: {
    output_dir?: string
    inputs_hash?: string
    product_id?: string
    canonical_output?: string
    engine?: string
    triggered_by?: string
    build?: BuildStatus
    /** Flow builds: the level and the chat brief the build started from. */
    level?: string | null
    build_id?: string
    chat_brief?: FlowChatBrief | null
  } | null
  last_error?: string | null
}

/** A vertical a Store kit DECLARES it serves (its own serves_verticals). */
export interface DeclaredVertical {
  vertical: string
  kit: string
  build_ready: boolean
}

/** The country (ISO 3166 alpha-2) and currency (ISO 4217) the user typed. */
export interface DeclaredLocale {
  country: string
  currency: string
}

export const product = {
  get: (sid: string) => req<ProductDesign>('GET', `/v1/sessions/${sid}/product`),
  /** The Floor's vertical picker: options from the Store kits' declarations,
   *  plus the user's current choice and declared country/currency. */
  verticals: (sid: string) =>
    req<{
      verticals: DeclaredVertical[]
      chosen: string | null
      default: string
      country?: string | null
      currency?: string | null
      build_level?: string | null
      intake?: IntakeState
    }>(
      'GET',
      `/v1/sessions/${sid}/product/verticals`,
    ),
  draft: (sid: string, brief: string, vertical_hint?: string) =>
    req<ProductDesign & { source?: string; yaml?: string; golden_suggestion?: GoldenSuggestion | null }>(
      'POST',
      `/v1/sessions/${sid}/product/draft`,
      {
        brief,
        vertical_hint,
      },
    ),
  // H1 (F-4): resolve the golden OFFERED on the current draft. Accept makes
  // the offered golden the session blueprint; decline keeps the user's draft
  // and clears the offer. Both return the resulting blueprint.
  acceptGolden: (sid: string) =>
    req<{ ok: boolean; blueprint: Record<string, unknown>; yaml?: string; source: string }>(
      'POST',
      `/v1/sessions/${sid}/product/draft/accept-golden`,
      {},
    ),
  declineGolden: (sid: string) =>
    req<{ ok: boolean; blueprint: Record<string, unknown>; source: string }>(
      'POST',
      `/v1/sessions/${sid}/product/draft/decline-golden`,
      {},
    ),
  approve: (sid: string, approve: boolean, blueprint?: Record<string, unknown>) =>
    req<{ ok: boolean; blueprint_approved: boolean }>('POST', `/v1/sessions/${sid}/product/approve`, {
      approve,
      blueprint,
    }),
  generate: (sid: string) =>
    req<ProductDesign & { ok: boolean }>('POST', `/v1/sessions/${sid}/product/generate`, {}),
  buildStatus: async (sid: string) => {
    const body = await req<{ ok: boolean; product_id?: string; build: BuildStatus; actions?: string[] }>(
      'GET',
      `/v1/sessions/${sid}/product/build-status`,
    )
    // The server's allowed actions travel with the build they belong to.
    return Array.isArray(body.actions) ? { ...body, build: { ...body.build, actions: body.actions } } : body
  },
  /** Flow-engine build status (the new engine's real vocabulary, ruling 1). */
  flowStatus: (sid: string) =>
    req<FlowStatus>('GET', `/v1/sessions/${sid}/product/flow-status`),
  /** Start a flow build (steps 1-9, background) from a chat brief. */
  flowStart: (sid: string, chatBrief: Record<string, unknown>) =>
    req<{ ok: boolean; status: string; build_id: string; level?: string | null; status_url: string }>(
      'POST',
      `/v1/sessions/${sid}/product/flow/start`,
      { chat_brief: chatBrief },
    ),
  /** Pick a stopped or interrupted flow build up at the step it stopped on. */
  flowTryAgain: (sid: string) =>
    req<{ ok: boolean; status: string; build_id: string; step: number; status_url: string }>(
      'POST',
      `/v1/sessions/${sid}/product/flow/try-again`,
    ),
  /** The owner takes one safety rule that nobody tried as it is. */
  flowAcceptUntried: (sid: string, id: string) =>
    req<{ ok: boolean; left: number }>('POST', `/v1/sessions/${sid}/product/flow/accept-untried`, { id }),
  coderControl: (sid: string, action: 'pause' | 'stop' | 'resume') =>
    req<{ ok: boolean; control: { action: string } }>(
      'POST',
      `/v1/sessions/${sid}/product/coder-control`,
      { action },
    ),
  // F-10b: the Floor "+" derives its accept-set from the backend and never
  // hardwires the format list; upload/status/result drive the progress + list.
  uploadAllowed: (sid: string) =>
    req<UploadAllowed>('GET', `/v1/sessions/${sid}/upload/allowed`),
  uploadFiles: (sid: string, files: File[]) =>
    uploadMultipart(`/v1/sessions/${sid}/upload`, files),
  uploadStatus: (sid: string) =>
    req<UploadStatus>('GET', `/v1/sessions/${sid}/upload/status`),
  uploadResult: (sid: string) =>
    req<UploadResult>('GET', `/v1/sessions/${sid}/upload/result`),
}

export interface UploadAllowed {
  extensions: string[]
  accept: string
  max_files: number
  max_file_bytes: number
  entitled: boolean
}

export interface UploadStatus {
  status: string
  source_name?: string | null
  total_chunks?: number | null
  message?: string | null
}

export interface UploadResult {
  status: string
  total_chunks?: number | null
  failed_files?: unknown[] | null
  message?: string | null
}

/** Multipart POST (one in-flight upload): the browser sets the multipart
 *  boundary, so Content-Type must NOT be forced to JSON. */
async function uploadMultipart(path: string, files: File[]): Promise<{ files_received?: number; job_id?: string; status?: string }> {
  const form = new FormData()
  for (const f of files) form.append('files', f, f.name)
  const res = await fetch(`${API_BASE}${path}`, {
    method: 'POST',
    headers: authHeaders(false),
    credentials: 'include',
    body: form,
  })
  const text = await res.text()
  let data: unknown
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = { raw: text }
  }
  if (!res.ok) {
    const d = data as { detail?: unknown; error?: unknown } | null
    const msg = d?.detail ?? d?.error ?? res.statusText
    throw new ApiError(res.status, typeof msg === 'string' ? msg : JSON.stringify(msg))
  }
  return (data ?? {}) as { files_received?: number; job_id?: string; status?: string }
}

export type AcceptanceScore = {
  passed?: number
  total?: number
  ok?: boolean
  missing?: boolean
  score?: string
  lines?: { name?: string; status?: string; detail?: string }[]
}

export type BuildAuthorship = {
  artifacts?: number
  agent_written?: number
  templated?: number
  action_py?: number
  agent_artifacts?: string[]
  cli_authored_ids?: string[]
  kept_handler_ids?: string[]
  /** Required capability count from the brief/blueprint. Scales the floor. */
  n_required?: number
  coder_failures?: Record<string, string>
}

export type BuildPhaseRef = {
  id: string
  label?: string
}

export type BuildPhaseProgress = {
  done: number
  total: number
  fraction?: number
  stage?: string
}

/** F3: one row per build phase, from the ledger — never a concatenated string. */
export type PhaseTrailEntry = {
  phase: string
  outcome: 'not_reached' | 'running' | 'passed' | 'failed' | 'aborted'
  reason?: string
  location?: string
  timestamp?: string | null
  detail?: string
}

/** F3: the first failing/aborted phase. J2 (ORDERS_04NOV_2000Z): the Floor shows
 *  a one-line `summary` and the `ref` the full detail is filed under, never the
 *  raw payload — so `detail` is no longer on the wire type. `code` is the stable
 *  reason token the UI decides on; phase/location/reason stay for the F3 trail. */
export type BuildFailure = {
  phase?: string
  outcome?: string
  reason?: string
  location?: string
  timestamp?: string | null
  code?: string
  summary?: string
  ref?: string
  /** How the build stopped, from typed ledger fields: out_of_time,
   *  check_refused, rounds_spent, could_not_run, stopped_by_owner, unexpected. */
  kind?: string
  /** The class's short verb phrase ("ran out of time"); the Floor puts its
   *  own stage label in front. */
  title?: string
  /** One sentence: what continuing does for this kind of stop. */
  next?: string
}

/** What the grader itself recorded in the attempt now standing. */
export type BuildGrader = {
  state: 'certified' | 'refused' | 'sent_back' | 'stopped' | string
  tier?: string
  round?: number
  budget?: number
  /** One row per finding of the grader's newest verdict, written by the server. */
  findings?: BuildGraderFinding[]
  /** How many items the hand-back actually sent the writer. */
  sent_to_writer?: number
  /** The server's one sentence above the findings; empty when none show. */
  headline?: string
}

/** One grader finding: ``what`` and ``place`` are plain words; the rest is machine text. */
export interface BuildGraderFinding {
  rule: string
  what: string
  /** The grader's own locator (a capability id, a file path): machine text. */
  where: string
  /** The locator in plain words for the card face; empty for a file. */
  place?: string
  owner: 'writer' | 'factory' | 'run' | ''
  quote: string
}

/** One line of the coding agent's own narration. */
export interface BuildActivityLine {
  ts?: string | null
  role?: string | null
  text: string
}

/** Where a queued writer stands in the build-slot FIFO. */
export interface BuildQueuePlace {
  position?: number | null
  ahead?: number | null
  since?: string | null
  waited_s?: number | null
}

/** One check the foreman proposed. `floor_entry` is a pre-filled
 *  acceptance_floor.v2.json entry for a human to review and paste; the
 *  Floor only copies it -- nothing writes the floor file from the UI. */
export interface SuggestedCheck {
  name: string
  rule: string
  evidence_count: number
  source: string
  floor_entry: Record<string, unknown>
}

export interface BuildDecision {
  class: 'REWORK' | 'ADVISORY' | 'REGENERATE_TEST' | 'STOP' | string
  gate: string
  gate_name?: string
  round_gate: number
  gate_budget: number
  round_build: number
  build_ceiling: number
  check: string
  finding: string
  reason?: string
}

/** The writer-continuation decision, as the runner recorded it. */
export type WriterPass = {
  continuing: boolean
  pass: number | null
  max_passes: number | null
  writer_minutes: number
  ceiling_minutes: number | null
  text: string
  ts: string
}

/** The closed set of ways a build can end early (server failure_record.STOP_KINDS). */
export type StopKind =
  | 'time_ran_out'
  | 'check_failed'
  | 'nothing_produced'
  | 'service_interrupted'
  | 'no_progress'
  | 'user_stopped'
  | 'not_found'

/** The one "ended because" record of a build that ended early (PR-11). The
 *  page writes its sentence from the typed fields; ``plain`` is the server's
 *  own sentence for the cause; everything under ``technical`` is machine text
 *  for Technical detail only. */
export interface StopRecord {
  kind: StopKind | string
  plain?: string
  /** The check's own plain sentence, sent by the server; null when it has none. */
  check_plain?: string | null
  /** The build service restarted under the run (not a failure in place). */
  restarted?: boolean
  /** Wire id of the step it ended in. */
  step?: string
  step_index?: number | null
  steps_total?: number | null
  steps_done?: number
  fix_rounds?: number
  elapsed_s?: number | null
  technical?: { code?: string; reason_chain?: string[]; message?: string; reference?: string }
}

/** The build's own declared end, on the server clock (build_jobs.declared_deadline). */
export interface BuildDeadline {
  /** The ledger event the end is measured from (RUN_STARTED, REWORK, ...). */
  anchor?: string | null
  /** The wall that event opened, in seconds. */
  ceiling_s?: number
  gate_wall_s?: number
  /** Seconds from the read to the declared end. */
  deadline_in_s: number
}

export type BuildStatus = {
  state: 'not_started' | 'unknown' | 'building' | 'succeeded' | 'failed' | 'stalled' | 'waiting' | 'not_found'
  /** The one stop record of a build that ended early, or of one the server cannot find. */
  stop?: StopRecord | null
  /** The build's own declared end. Null when the record declares none. */
  deadline?: BuildDeadline | null
  /** The actions the server accepts in this state, in its order (build-status). */
  actions?: string[] | null
  detail?: string
  findings?: string[]
  cycle?: string
  outcome?: string
  /** True only after a SUCCESS that closed a pilot cycle (Store-green). */
  pilot_ready?: boolean
  /** True when the Floor will (or did) auto-open a pilot cycle after code SUCCESS. */
  auto_pilot?: boolean
  /** The build level the user chose and the gate that level stops at, as the
   *  run recorded it in its own ledger. Null for a run that declared none. */
  build_level?: { build_level: string; stop_gate: string } | null
  /** Fail-closed founding-customer grade. SCAFFOLD when pilot_ready is false. */
  level_grade?: {
    level?: string
    pilot_ready?: boolean
    full_pilot?: boolean
    founding_customer_ready?: boolean
    blockers?: string[]
    three_gate?: Record<string, string>
    acceptance?: AcceptanceScore
  }
  /** Store-green measured score. Authorship is not acceptance. */
  acceptance?: AcceptanceScore
  phases?: string[]
  completed?: string[]
  phases_done?: number
  phases_total?: number
  current_phase?: BuildPhaseRef | null
  phase_index?: number
  phase_total?: number
  phase_progress?: BuildPhaseProgress
  /** F3: per-phase outcome trail; the red stage the user is watching. */
  phase_trail?: PhaseTrailEntry[]
  /** F3: the failed verdict standing now (never the first one seen). */
  failure?: BuildFailure | null
  /** Null until the grader has spoken in this attempt. */
  grader?: BuildGrader | null
  /** A FAILED build is still a product: never certified, never green. */
  certified?: boolean
  /** FAILED(gate, check, finding), read once from the run's terminal event. */
  failed?: { gate: string; check: string; finding: string } | null
  failed_label?: string | null
  /** One sentence: what continuing does for this kind of stop. */
  next_continue?: string
  /** F5: what was tried, where it stopped, why -- read from the ledger;
   *  ``source`` is ``ledger`` (rendered by code) or ``model`` (validated
   *  against the ledger). */
  failure_narrative?: { text: string; source: string; cites?: string[] } | null
  /** The runner rule's decisions, in order: gate, class (REWORK / ADVISORY /
   *  REGENERATE_TEST / STOP), this gate's round of its budget, the build's
   *  round of its ceiling, check, finding. */
  decisions?: BuildDecision[]
  /** The STOP decision that ended the build, when the rule stopped it. */
  stopped?: BuildDecision | null
  /** Checks the foreman PROPOSED (audit pass after TESTER green, or a rework
   *  round) for a human to accept into the acceptance floor. Read-only
   *  suggestions -- never a verdict. */
  suggested_checks?: SuggestedCheck[]
  /** The first failure of a run that went on to SUCCEED -- history, not an alert. */
  recovered_failure?: BuildFailure | null
  /** Client's delivery choice + repo URL when github_repo was delivered. */
  delivery_format?: string
  repo_url?: string
  last_event?: string | null
  /** Set while the writer waits its turn for a build slot (a full slot
   *  queues, never fails): its place in the FIFO and how long it has waited. */
  queued?: BuildQueuePlace | null
  /** The runner's newest writer-continuation decision for this run: a
   *  writer cut at its wall while still working continues in another pass,
   *  bounded by a pass limit and the run's ceiling. */
  writer_pass?: WriterPass | null
  /** Tail of the agent's own narration, newest last. The Floor renders
   *  it as a live log: a single replaced sentence cannot distinguish a
   *  working agent from a wedged one. */
  activity_log?: BuildActivityLine[]
  last_event_at?: string | null
  /** When the run started (ISO time), when the record carries it (the flow build). */
  started_at?: string | null
  last_event_age_s?: number
  next_phase?: BuildPhaseRef | null
  stale?: boolean
  /** True while the last ledger NOTE is an in-flight coder LLM call. */
  model_call_in_progress?: boolean
  /** Wall-clock seconds the current coder LLM call may occupy. */
  model_call_deadline_s?: number
  activity?: string
  activity_stage?: string
  activity_done?: number
  activity_total?: number
  authorship?: BuildAuthorship
  /** Required-capability count when authorship is missing (failed re-eval). */
  n_required?: number
  honesty?: string
  /** Owner Pause / Stop / Resume for the live coder session. */
  coder_control?: 'run' | 'pause' | 'stop' | string
  /** Tail of docs/coder_session.log — the live coder session. */
  coder_log?: string
  coder_brief_present?: boolean
  coder_log_present?: boolean
  coder_receipt?: {
    via?: string
    ok?: boolean
    detail?: string
    blocker?: string | null
    honesty_class?: string | null
    model?: string
    factory_llm_generate_fallthrough?: boolean
    cli_authored_ids?: string[]
  }
  brief_dispatch?: string | null
  /**
   * Client-only: when this ledger event was first observed in the UI.
   * Lets the heartbeat advance even if the server keeps returning a frozen
   * ``last_event_age_s`` on every poll.
   */
  client_observed_at_ms?: number
  /** Client-only: ``last_event_age_s`` at ``client_observed_at_ms``. */
  client_base_age_s?: number
  /**
   * Client-only: phase_progress.done stepped down for the same stage
   * (e.g. handlers 3/5 → 1/5 on a new WRITER pass).
   */
  client_wave_reset?: boolean
}

export async function awaitBuild(
  sid: string,
  onProgress?: (s: BuildStatus) => void,
  { intervalMs = 4000, timeoutMs = 180 * 60 * 1000 } = {},
): Promise<BuildStatus> {
  const deadline = Date.now() + timeoutMs
  for (;;) {
    const { build } = await product.buildStatus(sid)
    onProgress?.(build)
    if (build.state === 'succeeded') return build
    if (build.state === 'failed' || build.state === 'stalled') {
      return {
        ...build,
        state: 'failed',
        detail: build.detail ?? 'build stalled',
      }
    }
    if (build.state === 'unknown') {
      return { ...build, state: 'succeeded' }
    }
    // A build the server cannot find stays in its own state: polling again
    // cannot find it; "Check again" asks once more.
    if (build.state === 'not_found') return build
    if (Date.now() > deadline) {
      return { ...build, state: 'failed', detail: 'build timed out client-side' }
    }
    await new Promise((r) => setTimeout(r, intervalMs))
  }
}

/**
 * Keep polling across succeed → building (pilot reopen). Stops only on
 * failed/stalled or abort. Floor/Platforms use this so a FINISHED banner
 * cannot stay pinned while a pilot cycle is live.
 */
export async function watchBuildStatus(
  sid: string,
  onProgress: (s: BuildStatus) => void,
  { intervalMs = 4000, signal }: { intervalMs?: number; signal?: AbortSignal } = {},
): Promise<void> {
  while (!signal?.aborted) {
    const { build } = await product.buildStatus(sid)
    if (signal?.aborted) return
    onProgress(build)
    // Sticky pre-#392 THIN_AUTHORSHIP may still unlock after live
    // n_required re-eval — keep polling so Platforms cannot freeze on
    // a cached RUN_FAILED / need≥5 tick. Other terminal failures stop.
    const stickyThin = /FACTORY_CODE_CLI_THIN_AUTHORSHIP/i.test(build.detail || '')
    if ((build.state === 'failed' && !stickyThin) || build.state === 'stalled' || build.state === 'not_found') return
    await new Promise<void>((resolve) => {
      const t = setTimeout(resolve, intervalMs)
      const onAbort = () => {
        clearTimeout(t)
        resolve()
      }
      if (signal) {
        if (signal.aborted) {
          onAbort()
          return
        }
        signal.addEventListener('abort', onAbort, { once: true })
      }
    })
  }
}

export async function downloadProductPackage(
  sid: string,
  opts?: { asIs?: boolean },
): Promise<void> {
  const qs = opts?.asIs ? '?as_is=1' : ''
  const res = await fetch(`${API_BASE}/v1/sessions/${sid}/product/package${qs}`, {
    credentials: 'include',
    headers: authHeaders(false),
  })
  if (!res.ok) {
    const txt = await res.text().catch(() => '')
    throw new ApiError(res.status, txt || `export failed (${res.status})`)
  }
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  const cd = res.headers.get('content-disposition') || ''
  const m = cd.match(/filename="?([^"";]+)?"?/)
  a.href = url
  a.download = m ? m[1] : 'cerebrumdev-product.zip'
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

export interface BillingStatus {
  plan?: string
  subscription_status?: string
  trial_ends_at?: string | null
  trial_days_left?: number | null
  entitled?: boolean
  checkout_available?: boolean
  enforcement?: boolean
  [k: string]: unknown
}

/**
 * Factory access is paused only when the backend would actually refuse.
 *
 * The backend gate reads:
 *
 *     if not enforcement_enabled(): return principal   # off => always pass
 *     if not is_entitled(...):      raise 402
 *
 * but `entitled` in the status payload is computed from the subscription
 * alone and never consults enforcement. Pausing on `entitled` by itself meant
 * that with BILLING_ENFORCEMENT off the API served the account while this flag
 * hard-disabled the composer -- locked out of a UI whose backend was open.
 * Mirror the backend: enforcement off => never paused.
 *
 * `enforcement` undefined (older backend, or a status call that failed and
 * resolved to null) keeps the previous behaviour: paused iff entitled is
 * explicitly false.
 */
export function factoryAccessPaused(
  status: Pick<BillingStatus, 'entitled' | 'enforcement'> | null | undefined,
): boolean {
  if (status?.enforcement === false) return false
  return status?.entitled === false
}

export function trialDaysLeft(status: BillingStatus): number | null {
  if (typeof status.trial_days_left === 'number') return status.trial_days_left
  if (!status.trial_ends_at) return null
  const end = Date.parse(status.trial_ends_at)
  if (Number.isNaN(end)) return null
  return Math.max(0, Math.ceil((end - Date.now()) / 86_400_000))
}

export type SubscriptionDisplay = {
  planLabel: string
  statusLabel: string
  showTrialDays: boolean
  trialDaysLeft: number | null
  accessLabel: 'Active' | 'Paused'
  /** Which plan card is the live one — never both. */
  currentPlan: 'trial' | 'factory'
}

/**
 * One coherent read of /v1/billing/status.
 * The store keeps subscription_status='trialing' after the clock runs out
 * (entitled=false, trial_days_left=0). Do not paint that as a live trial.
 */
export function subscriptionDisplay(status: BillingStatus): SubscriptionDisplay {
  const raw = String(status.subscription_status ?? status.status ?? 'none')
    .toLowerCase()
    .replace(/_/g, ' ')
  const days = trialDaysLeft(status)
  const paused = factoryAccessPaused(status)
  const planFromApi = status.plan ? String(status.plan) : ''
  const expiredTrial = raw === 'trialing' && status.entitled === false

  if (expiredTrial) {
    return {
      planLabel: planFromApi || 'trial',
      statusLabel: 'expired',
      showTrialDays: false,
      trialDaysLeft: days,
      accessLabel: 'Paused',
      currentPlan: 'trial',
    }
  }

  let planLabel = planFromApi
  if (!planLabel) {
    if (raw === 'active') planLabel = 'factory'
    else if (raw === 'trialing') planLabel = 'trial'
    else planLabel = raw
  }

  const currentPlan: 'trial' | 'factory' =
    planLabel.toLowerCase() === 'factory' || raw === 'active' ? 'factory' : 'trial'

  return {
    planLabel,
    statusLabel: raw,
    showTrialDays: raw === 'trialing' && days !== null && days > 0,
    trialDaysLeft: days,
    accessLabel: paused ? 'Paused' : 'Active',
    currentPlan,
  }
}

export const billing = {
  status: async () => {
    const raw = await req<BillingStatus & { billing?: BillingStatus; ok?: boolean }>(
      'GET',
      '/v1/billing/status',
    )
    if (raw.billing && typeof raw.billing === 'object') {
      return { ...raw.billing, ok: raw.ok }
    }
    return raw
  },
  checkout: () =>
    req<{ url?: string; checkout_url?: string }>('POST', '/v1/billing/checkout', {}),
  portal: () => req<{ url?: string; portal_url?: string }>('POST', '/v1/billing/portal', {}),
}

export const domains = {
  list: () => req<{ domains?: unknown[] }>('GET', '/v1/domains/'),
}

/** Named /health blocker when the coder CLI is on PATH but config.toml is missing. */
export const FACTORY_CODE_CLI_CREDENTIALS_MISSING = 'FACTORY_CODE_CLI_CREDENTIALS_MISSING'
/** Named /health blocker when config.toml exists but default_model is unusable. */
export const FACTORY_CODE_CLI_NO_MODEL = 'FACTORY_CODE_CLI_NO_MODEL'
/** Coder receipt / WRITER honesty when FACTORY_CODE_CLI exited non-zero. */
export const FACTORY_CODE_CLI_FAILED = 'FACTORY_CODE_CLI_FAILED'
/** Provider 429 / insufficient-balance / account-suspended CLI miss. */
export const FACTORY_CODE_CLI_BILLING = 'FACTORY_CODE_CLI_BILLING'

export type FactoryCodeCliProbe = {
  command?: string | null
  provider?: string | null
  available?: boolean
  resolved?: string | null
  credentials_file_present?: boolean
  deepseek_key_present?: boolean
  default_model?: string | null
  default_model_configured?: boolean
  requires_cli?: boolean
  requires_kimi_credentials?: boolean
  requires_deepseek_credentials?: boolean
  cursor_ba_available?: boolean
  blocker?: string | null
  error?: string
}

export type HealthStatus = {
  status?: string
  factory_code_cli?: FactoryCodeCliProbe
  [k: string]: unknown
}

/** Public /health — operators read factory_code_cli.blocker from here. */
export function getHealth(): Promise<HealthStatus> {
  return req<HealthStatus>('GET', '/health')
}
