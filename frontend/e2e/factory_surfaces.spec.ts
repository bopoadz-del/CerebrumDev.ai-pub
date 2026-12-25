import { expect, test, type Page } from '@playwright/test'
import { readFileSync } from 'node:fs'

import { postedAction, typedAction } from './floorActionClient'
import { SID as FLOOR_SID, mockFloorStates } from './fixtures/floorStates'

/**
 * Factory Floor / Your Platforms / Subscription / Account — beyond verify-email.
 * Routes are mocked so these pin the SPA contract without SMTP or a live coder.
 */

const BLUEPRINT = {
  product_name: 'Vineyard Platform',
  vertical: 'winery',
  summary: 'Tank, barrel and club operations for a family winery.',
  drafting_mode: 'architect_llm',
  capabilities: [
    { id: 'fermentation_tanks', description: 'Track tanks', strategy_hint: 'GENERATE' },
    { id: 'audit', description: 'Audit trails', strategy_hint: 'REUSE', block_ids: ['audit'] },
  ],
}

const LETTINGS_BLUEPRINT = {
  product_name: 'Residential Lettings Platform',
  vertical: 'residential_lettings',
  summary: 'Factory golden for a residential-lettings platform.',
  drafting_mode: 'golden',
  drafting_note: 'Drafted from the golden residential-lettings blueprint.',
  capabilities: [
    {
      id: 'unit_registry_and_vacancy_tracking',
      description: 'Register a residential unit and track vacancy.',
      strategy_hint: 'REUSE',
      block_ids: ['analytics'],
    },
    {
      id: 'viewing_management',
      description: 'Record a viewing and notify the assigned team.',
      strategy_hint: 'COMPOSE',
      block_ids: ['team', 'workflow', 'notification'],
    },
    {
      id: 'maintenance_issue_tracking',
      description: 'Raise a maintenance issue against a unit.',
      strategy_hint: 'REUSE',
      block_ids: ['team'],
    },
    {
      id: 'tenancy_application_pipeline',
      description: 'Record a tenancy application and attach documents.',
      strategy_hint: 'COMPOSE',
      block_ids: ['team', 'document_engine'],
    },
  ],
}

const LETTINGS_BUILDING = {
  ok: true,
  product_id: 'residential-lettings',
  build: {
    state: 'building',
    phases_done: 2,
    phases_total: 5,
    current_phase: { id: 'WRITER', label: 'Platform manufacturer' },
    phase_index: 3,
    phase_total: 5,
    next_phase: { id: 'TESTER', label: 'Acceptance inspector' },
    phase_progress: { done: 2, total: 4, fraction: 0.5, stage: 'handlers' },
    last_event: 'wrote handler viewing_management',
    last_event_age_s: 8,
    stale: false,
    activity: 'wrote handler viewing_management',
    completed: ['COLLECTOR', 'CLONER'],
  },
}

async function expectNoGoldFinished(page: Page) {
  await expect(page.getByText(/Finished —/)).toHaveCount(0)
  await expect(page.getByText(/Download ready/)).toHaveCount(0)
  await expect(page.getByRole('heading', { name: /Finished/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download platform (.zip)' })).toHaveCount(0)
}

async function mockVerifiedFactory(
  page: Page,
  billing?: {
    entitled?: boolean
    trial_days_left?: number
    plan?: string
    subscription_status?: string
  },
) {
  await page.addInitScript(() => {
    localStorage.removeItem('cerebrum.factory.token')
    localStorage.setItem('cerebrum.factory.email', 'e2e.floor@factory.dev')
  })
  await page.route('**/v1/auth/me', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        email: 'e2e.floor@factory.dev',
        email_verified: true,
        account_id: 'acct_e2e_floor',
      }),
    })
  })
  await page.route(/\/v1\/sessions\/?$/, async (route) => {
    const method = route.request().method()
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(
        method === 'GET' ? { sessions: [{ session_id: 'sess_e2e_floor' }] } : { session_id: 'sess_e2e_floor' },
      ),
    })
  })
  await page.route(/\/v1\/domains(\/|$)/, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ domains: [] }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ session_id: 'sess_e2e_floor' }),
    })
  })
  await page.route('**/v1/billing/status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        billing: {
          plan: billing?.plan ?? 'trial',
          subscription_status: billing?.subscription_status ?? 'trialing',
          trial_days_left: billing?.trial_days_left ?? 3,
          entitled: billing?.entitled ?? true,
          checkout_available: false,
        },
      }),
    })
  })
  await page.route('**/health', async (route) => {
    if (new URL(route.request().url()).pathname !== '/health') {
      await route.fallback()
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        status: 'ok',
        factory_code_cli: {
          available: true,
          credentials_file_present: true,
          requires_kimi_credentials: true,
        },
      }),
    })
  })
}

function sse(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
}

test('Floor drafts a feature list and Approve & build starts the coding agent', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.route('**/v1/sessions/sess_e2e_floor/chat', async (route) => {
    // The Approve & build button sends the TYPED action; the message text
    // never decides it (#637).
    const posted = route.request().postDataJSON() as { action?: string; value?: string }
    let body = sse('done', '')
    if (JSON.stringify(postedAction(posted)) === JSON.stringify(typedAction('approve'))) {
      body =
        sse('generation', {
          summary:
            'The chat LLM started the coding agent. Build started for vineyard: the coding agent has taken over the floor and is writing 2 capability(ies).',
          triggered_by: 'chat_llm',
          generation: { engine: 'runner', product_id: 'vineyard', triggered_by: 'chat_llm' },
        }) + sse('done', '')
    } else {
      body =
        sse('blueprint', {
          summary: 'Blueprint drafted: Vineyard Platform (winery). Drafted by the architect LLM.',
          blueprint: BLUEPRINT,
        }) + sse('done', '')
    }
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body,
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'vineyard',
        build: {
          state: 'building',
          phases_done: 2,
          phases_total: 5,
          current_phase: { id: 'WRITER', label: 'Platform manufacturer' },
          phase_index: 3,
          phase_total: 5,
          next_phase: { id: 'TESTER', label: 'Acceptance inspector' },
          phase_progress: { done: 2, total: 4, fraction: 0.5, stage: 'handlers' },
          last_event: 'wrote handler inventory_management',
          last_event_age_s: 8,
          stale: false,
          activity: 'wrote handler inventory_management',
          completed: ['COLLECTOR', 'CLONER'],
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await page.getByPlaceholder(/Try:/).fill('Build me a vineyard management platform for a family winery')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByText('architect LLM')).toBeVisible()
  await expect(page.getByText('Vineyard Platform')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve & build' })).toBeEnabled()
  await page.getByRole('button', { name: 'Approve & build' }).click()
  await expect(page.getByText('coding agent', { exact: true })).toBeVisible()
  await expect(page.getByText('chat LLM', { exact: true })).toBeVisible()
  // PR-07 (L5-09): the card names the state, not the actor; PR-10: the
  // stepper names the step from the name table, never an old kernel label.
  await expect(page.getByRole('status')).toContainText(/Building at step 3 of 5/)
  await expect(page.getByTestId('floor-stepper-caption')).toHaveText('Workers')
  await expect(page.getByPlaceholder(/coding agent has taken over/i)).toBeDisabled()
})

// The five stage names, in build order, from the one name table
// (stepNames.json). The record keeps its role ids; only the screen names them.
const STAGE_NAMES = ['Collector', 'Researcher', 'Workers', 'Tester', 'Store Manager']

const RECORDED_RUNS = [
  {
    title: 'a running build',
    heading: /^Building/,
    caption: 'Workers',
    build: {
      state: 'building',
      phases: ['COLLECTOR', 'CLONER', 'WRITER', 'TESTER', 'STORE_MANAGER'],
      completed: ['COLLECTOR', 'CLONER'],
      current_phase: { id: 'WRITER', label: 'Platform manufacturer' },
      phase_index: 3,
      phase_total: 5,
      last_event_age_s: 5,
      stale: false,
    },
  },
  {
    // A record written before the stage names: no phases list, only the
    // per-phase trail and the stored role ids, stopped at the test step.
    title: 'a stopped build recorded before the stage names',
    heading: /^Stopped/,
    caption: 'Tester',
    build: {
      state: 'failed',
      cycle: 'code',
      outcome: 'FAILED_GATE',
      pilot_ready: false,
      phase_trail: [
        { phase: 'COLLECTOR' },
        { phase: 'CLONER' },
        { phase: 'WRITER' },
        { phase: 'TESTER' },
        { phase: 'STORE_MANAGER' },
      ],
      completed: ['COLLECTOR', 'CLONER', 'WRITER'],
      failure: { phase: 'TESTER', location: 'TESTER', reason: 'suite_red', title: 'did not pass' },
    },
  },
]

// The desktop default and the narrowest phone the phone specs target.
const STAGE_VIEWPORTS = [null, { width: 360, height: 780 }]

for (const run of RECORDED_RUNS) for (const viewport of STAGE_VIEWPORTS) {
  test(`the build screen names the five stages in order for ${run.title}${viewport ? ` at ${viewport.width}px` : ''}`, async ({ page }) => {
    if (viewport) await page.setViewportSize(viewport)
    await mockVerifiedFactory(page)
    await page.unroute('**/v1/sessions/sess_e2e_floor/product')
    await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          blueprint: BLUEPRINT,
          blueprint_approved: true,
          generation: { product_id: 'vineyard', engine: 'runner', triggered_by: 'chat_llm' },
        }),
      })
    })
    await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ ok: true, product_id: 'vineyard', build: run.build }),
      })
    })

    await page.goto('/')
    await expect(page.getByRole('heading', { name: run.heading })).toBeVisible({ timeout: 20_000 })
    const names = page.getByTestId('floor-stepper-name')
    await expect(names).toHaveText(STAGE_NAMES)
    for (let i = 0; i < STAGE_NAMES.length; i += 1) await expect(names.nth(i)).toBeVisible()
    await expect(page.getByTestId('floor-stepper-caption')).toHaveText(run.caption)
    // The stored ids stay in the record and the markup, never in the names.
    await expect(page.getByTestId('floor-stepper-row').locator('[data-step]')).toHaveCount(5)
    await expect(page.getByTestId('floor-stepper-row').locator('[data-step="STORE_MANAGER"]')).toHaveCount(1)
    await expect(page.getByTestId('floor-stepper')).not.toContainText(/COLLECTOR|CLONER|WRITER|TESTER|STORE_MANAGER/)
    if (viewport) {
      // On the phone no two names overlap, each name stays inside the screen
      // and inside the stepper row on all four sides, and the row stays at most 56px tall.
      const boxes = await names.evaluateAll((els) =>
        els.map((el) => {
          const r = el.getBoundingClientRect()
          return { left: r.left, right: r.right, top: r.top, bottom: r.bottom }
        }),
      )
      const row = await page.getByTestId('floor-stepper-row').boundingBox()
      expect(boxes.length).toBe(STAGE_NAMES.length)
      for (let i = 0; i < boxes.length; i += 1) {
        expect(boxes[i].left, `${STAGE_NAMES[i]} inside the screen`).toBeGreaterThanOrEqual(0)
        expect(boxes[i].right, `${STAGE_NAMES[i]} inside the screen`).toBeLessThanOrEqual(viewport.width)
        // The row, not only the screen: the card's padding would hide a name
        // that runs past the row's end. Half a pixel absorbs sub-pixel rounding.
        expect(boxes[i].left, `${STAGE_NAMES[i]} inside the row`).toBeGreaterThanOrEqual(row!.x - 0.5)
        expect(boxes[i].right, `${STAGE_NAMES[i]} inside the row`).toBeLessThanOrEqual(row!.x + row!.width + 0.5)
        expect(boxes[i].top, `${STAGE_NAMES[i]} inside the row`).toBeGreaterThanOrEqual(row!.y)
        expect(boxes[i].bottom, `${STAGE_NAMES[i]} inside the row`).toBeLessThanOrEqual(row!.y + row!.height)
        for (let j = 0; j < i; j += 1) {
          const apart =
            boxes[i].left >= boxes[j].right ||
            boxes[j].left >= boxes[i].right ||
            boxes[i].top >= boxes[j].bottom ||
            boxes[j].top >= boxes[i].bottom
          expect(apart, `${STAGE_NAMES[i]} clear of ${STAGE_NAMES[j]}`).toBe(true)
        }
      }
      expect(row!.height).toBeLessThanOrEqual(56)
    }
    if (process.env.STAGE_NAMES_SHOT_DIR) {
      await page.getByTestId('floor-stepper').screenshot({
        path: `${process.env.STAGE_NAMES_SHOT_DIR}/stepper-${run.caption.toLowerCase()}${viewport ? `-${viewport.width}` : ''}.png`,
      })
    }
  })
}

test('Floor New session starts a clean workspace after a failed run', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: BLUEPRINT,
        blueprint_approved: true,
        generation: {
          product_id: 'residential-lettings',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'residential-lettings',
        build: {
          state: 'failed',
          cycle: 'pilot',
          outcome: 'FAILED_BUDGET_SPENT',
          pilot_ready: false,
          detail:
            'rework budget of 3 exhausted; TESTER gate still failing: PRODUCT (pilot-marked suite): suite is red',
        },
      }),
    })
  })
  const created: string[] = []
  await page.unroute(/\/v1\/sessions\/?$/)
  await page.route(/\/v1\/sessions\/?$/, async (route) => {
    const method = route.request().method()
    if (method === 'POST') {
      created.push('sess_e2e_fresh')
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ session_id: 'sess_e2e_fresh' }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ sessions: [{ session_id: 'sess_e2e_floor' }] }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_fresh/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ session_id: 'sess_e2e_fresh' }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('heading', { name: /^Stopped/ })).toBeVisible()
  await expect(page.getByTestId('floor-build-state')).toContainText('Stopped')
  await expect(page.getByText(/taken over the floor/i)).toHaveCount(0)
  await expect(page.locator('.bp-drafting-mode', { hasText: 'coding agent' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download platform (.zip)' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'New session' })).toBeEnabled()
  // A new product is the header's New session; the action bar offers the
  // stopped state's two actions and More (PR-08's button matrix).
  await expect(
    page.getByTestId('floor-action-bar').locator('.action-list > .action-item').getByRole('button'),
  ).toHaveText(['Try again', 'Download copy'])
  await page.getByRole('button', { name: 'New session' }).click()
  await expect.poll(() => created).toEqual(['sess_e2e_fresh'])
  await expect(page.getByRole('heading', { name: /^Stopped/ })).toHaveCount(0)
  await expect(page.getByTestId('floor-build-state')).toHaveCount(0)
  await expect(page.getByPlaceholder(/Try:/)).toBeEnabled()
  await expect(page.getByText('session sess_e2e_fre…')).toBeVisible()
})

test('Floor ?session= deep-link selects that session — not list[0] Download', async ({ page }) => {
  const readyId = 'sess_45729bb0001'
  const failedId = 'sess_d5789a91d53b4bae'
  await mockVerifiedFactory(page)
  await page.unroute(/\/v1\/sessions\/?$/)
  await page.route(/\/v1\/sessions\/?$/, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        sessions: [{ session_id: readyId }, { session_id: failedId }],
      }),
    })
  })
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route(`**/v1/sessions/${readyId}/product`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: BLUEPRINT,
        blueprint_approved: true,
        generation: {
          product_id: 'vineyard',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route(`**/v1/sessions/${readyId}/product/build-status`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'vineyard',
        build: {
          state: 'succeeded',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 19, agent_written: 13, templated: 6 },
        },
      }),
    })
  })
  await page.route(`**/v1/sessions/${failedId}/product`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: BLUEPRINT,
        blueprint_approved: true,
        generation: {
          product_id: 'residential-lettings',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route(`**/v1/sessions/${failedId}/product/build-status`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'residential-lettings',
        build: {
          state: 'failed',
          cycle: 'pilot',
          outcome: 'FAILED_BUDGET_SPENT',
          pilot_ready: false,
          detail:
            'rework budget of 3 exhausted; TESTER gate still failing: PRODUCT (pilot-marked suite): suite is red',
        },
      }),
    })
  })

  await page.goto(`/?session=${failedId}`)
  await expect(page).toHaveURL(new RegExp(`/floor/${failedId}$`))
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('session sess_d5789a9…')).toBeVisible()
  await expect(page.getByText('session sess_45729bb…')).toHaveCount(0)
  await expect(page.getByRole('heading', { name: /^Stopped/ })).toBeVisible()
  await expect(page.getByTestId('floor-build-state')).toContainText('Stopped')
  await expectNoGoldFinished(page)
  // PR-08: Try again first, an as-is copy; Change answers and Start from
  // scratch in More.
  await expect(page.getByTestId('floor-try-again')).toBeEnabled()
  await expect(page.getByTestId('floor-take-copy')).toBeEnabled()
  await page.getByTestId('floor-action-more').click()
  await expect(page.getByTestId('floor-continue-with-intake')).toBeEnabled()
  await expect(page.getByTestId('floor-start-over')).toBeEnabled()
})

/** Live sess_cec9a1345b2049bb 1449 photograph — thin authorship, package 409. */
const VETCARE_THIN_BUILD = {
  state: 'succeeded',
  outcome: 'SUCCESS',
  cycle: 'pilot',
  pilot_ready: false,
  authorship: {
    artifacts: 24,
    agent_written: 6,
    templated: 18,
    action_py: 3,
    agent_artifacts: ['audit', 'vetcare_hub_veterinary_core', 'workflow'],
    cli_authored_ids: ['audit', 'vetcare_hub_veterinary_core', 'workflow'],
  },
  level_grade: {
    level: 'CODE_GREEN',
    founding_customer_ready: false,
    pilot_ready: false,
    full_pilot: false,
    three_gate: { CODE: 'PASS', PRODUCT: 'PASS', STORE: 'PASS' },
  },
}

const PILOT_READY_BUILD = {
  state: 'succeeded',
  outcome: 'SUCCESS',
  cycle: 'pilot',
  pilot_ready: true,
  acceptance: { passed: 12, total: 12, ok: true },
  authorship: {
    artifacts: 24,
    agent_written: 8,
    templated: 16,
    action_py: 8,
    agent_artifacts: ['audit', 'workflow', 'team', 'document_engine', 'validation', 'notification', 'analytics', 'billing'],
    cli_authored_ids: ['audit', 'workflow', 'team', 'document_engine', 'validation', 'notification', 'analytics', 'billing'],
  },
  level_grade: {
    level: 'STORE_GREEN',
    founding_customer_ready: false,
    pilot_ready: true,
    acceptance: { passed: 12, total: 12, ok: true },
    full_pilot: true,
    three_gate: { CODE: 'PASS', PRODUCT: 'PASS', STORE: 'PASS' },
  },
}

test('legacy ?session= thin VetCare matches Floor honesty — no Finished+Download', async ({
  page,
}) => {
  const thinId = 'sess_cec9a1345b2049bb'
  const readyId = 'sess_45729bb0001'
  await mockVerifiedFactory(page)
  await page.unroute(/\/v1\/sessions\/?$/)
  await page.route(/\/v1\/sessions\/?$/, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        sessions: [{ session_id: readyId }, { session_id: thinId }],
      }),
    })
  })
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route(`**/v1/sessions/${readyId}/product`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'Steward Kit', vertical: 'steward' },
        blueprint_approved: true,
        generation: { product_id: 'steward', engine: 'runner', triggered_by: 'chat_llm' },
      }),
    })
  })
  await page.route(`**/v1/sessions/${readyId}/product/build-status`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, product_id: 'steward', build: PILOT_READY_BUILD }),
    })
  })
  await page.route(`**/v1/sessions/${thinId}/product`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: {
          product_name: 'VetCare Hub',
          vertical: 'veterinary-care',
          drafting_mode: 'architect_llm',
        },
        blueprint_approved: true,
        generation: {
          product_id: 'veterinary-care',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route(`**/v1/sessions/${thinId}/product/build-status`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'veterinary-care',
        build: VETCARE_THIN_BUILD,
      }),
    })
  })

  await page.goto(`/?session=${thinId}`)
  await expect(page).toHaveURL(new RegExp(`/floor/${thinId}$`))
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('heading', { name: /^Ready/ })).toBeVisible()
  await expect(page.getByTestId('floor-prototype-pill')).toHaveText('Code-green (prototype)')
  await expect(page.getByText('session sess_cec9a13…')).toBeVisible()
  await expect(page.getByText('session sess_45729bb…')).toHaveCount(0)
  await expect(page.getByText(/Code-cycle prototype — 6 artifacts; 18 templated/)).toBeVisible()
  await expect(page.getByText(/Not yet pilot-ready/)).toBeVisible()
  await expectNoGoldFinished(page)
  await expect(page.getByText(/Store-green/)).toHaveCount(0)
  await expect(page.getByText(/Founding-customer-ready/)).toHaveCount(0)
  // PR-08: a refused certified download is not a button; its reason is visible.
  await expect(page.getByTestId('floor-download-platform')).toHaveCount(0)
  await expect(page.getByTestId('floor-action-note')).toContainText('Not available yet')
  await expect(page.getByRole('button', { name: 'Run pilot checks' })).toBeEnabled()
})

test('legacy ?session= overclaim Store-green thin VetCare still refuses gold Download', async ({
  page,
}) => {
  const thinId = 'sess_cec9a1345b2049bb'
  const readyId = 'sess_45729bb0001'
  await mockVerifiedFactory(page)
  await page.unroute(/\/v1\/sessions\/?$/)
  await page.route(/\/v1\/sessions\/?$/, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        sessions: [{ session_id: readyId }, { session_id: thinId }],
      }),
    })
  })
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route(`**/v1/sessions/${readyId}/product`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'Steward Kit', vertical: 'steward' },
        blueprint_approved: true,
        generation: { product_id: 'steward', engine: 'runner', triggered_by: 'chat_llm' },
      }),
    })
  })
  await page.route(`**/v1/sessions/${readyId}/product/build-status`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, product_id: 'steward', build: PILOT_READY_BUILD }),
    })
  })
  await page.route(`**/v1/sessions/${thinId}/product`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: {
          product_name: 'VetCare Hub',
          vertical: 'veterinary-care',
          drafting_mode: 'architect_llm',
        },
        blueprint_approved: true,
        generation: {
          product_id: 'veterinary-care',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route(`**/v1/sessions/${thinId}/product/build-status`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'veterinary-care',
        build: {
          ...VETCARE_THIN_BUILD,
          // Dishonest photograph: Finished / Store-green / Download enabled
          // while package 409s. Authorship floor must still refuse.
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          level_grade: {
            ...VETCARE_THIN_BUILD.level_grade,
            level: 'STORE_GREEN',
            pilot_ready: true,
            acceptance: { passed: 12, total: 12, ok: true },
          },
        },
      }),
    })
  })

  await page.goto(`/?session=${thinId}`)
  await expect(page).toHaveURL(new RegExp(`/floor/${thinId}$`))
  await expect(page.getByRole('heading', { name: /^Ready/ })).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByTestId('floor-prototype-pill')).toHaveText('Code-green (prototype)')
  await expectNoGoldFinished(page)
  await expect(page.getByText(/Store-green/)).toHaveCount(0)
  // PR-08: a refused certified download is not a button; its reason is visible.
  await expect(page.getByTestId('floor-download-platform')).toHaveCount(0)
  await expect(page.getByTestId('floor-action-note')).toContainText('Not available yet')
})

test('legacy ?session= pilot-ready kit still offers Download on the canonical Floor', async ({
  page,
}) => {
  const readyId = 'sess_45729bb0001'
  await mockVerifiedFactory(page)
  await page.unroute(/\/v1\/sessions\/?$/)
  await page.route(/\/v1\/sessions\/?$/, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ sessions: [{ session_id: readyId }] }),
    })
  })
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route(`**/v1/sessions/${readyId}/product`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'Steward Kit', vertical: 'steward' },
        blueprint_approved: true,
        generation: { product_id: 'steward', engine: 'runner', triggered_by: 'chat_llm' },
      }),
    })
  })
  await page.route(`**/v1/sessions/${readyId}/product/build-status`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, product_id: 'steward', build: PILOT_READY_BUILD }),
    })
  })

  await page.goto(`/?session=${readyId}`)
  await expect(page).toHaveURL(new RegExp(`/floor/${readyId}$`))
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('heading', { name: /^Ready/ })).toBeVisible()
  await expect(page.getByTestId('floor-pilot-ready-pill')).toHaveText('Store-green')
  const download = page.getByRole('button', { name: 'Download platform (.zip)' })
  await expect(download).toBeVisible()
  await expect(download).toBeEnabled()
})

test('WRITER session A bound → /floor/{B} hydrates finished B, not A', async ({ page }) => {
  const writerA = 'sess_d10dfc2890f7487b'
  const finishedB = 'sess_cec9a1345b2049bb'
  await mockVerifiedFactory(page)
  await page.unroute(/\/v1\/sessions\/?$/)
  await page.route(/\/v1\/sessions\/?$/, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        sessions: [{ session_id: writerA }, { session_id: finishedB }],
      }),
    })
  })
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route(`**/v1/sessions/${writerA}/product`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: {
          product_name: 'InsureDistribute Platform',
          vertical: 'insurance-distribution',
        },
        blueprint_approved: true,
        generation: {
          product_id: 'insurance-distribution',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route(`**/v1/sessions/${writerA}/product/build-status`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'insurance-distribution',
        build: {
          state: 'building',
          current_phase: { id: 'WRITER', label: 'Platform manufacturer' },
          phase_index: 3,
          phase_total: 5,
          last_event: 'wrote handler intake',
        },
      }),
    })
  })
  await page.route(`**/v1/sessions/${finishedB}/product`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: {
          product_name: 'VetCare',
          vertical: 'veterinary-care',
          drafting_mode: 'architect_llm',
        },
        blueprint_approved: true,
        generation: {
          product_id: 'veterinary-care',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route(`**/v1/sessions/${finishedB}/product/build-status`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'veterinary-care',
        build: {
          state: 'succeeded',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 24, agent_written: 8, templated: 16 },
          level_grade: {
            level: 'STORE_GREEN',
            founding_customer_ready: false,
            pilot_ready: true,
            acceptance: { passed: 12, total: 12, ok: true },
            three_gate: { CODE: 'PASS', PRODUCT: 'PASS', STORE: 'PASS' },
          },
        },
      }),
    })
  })

  await page.goto(`/floor/${writerA}`)
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('session sess_d10dfc2…')).toBeVisible()
  await expect(page.getByText(/Step 3 of 5 — Workers \(writing the code\)/)).toBeVisible()
  await expect(page.getByRole('heading', { name: /^Building/ })).toBeVisible()

  await page.evaluate((id) => {
    window.history.pushState(null, '', `/floor/${id}`)
  }, finishedB)

  await expect(page.getByText('session sess_cec9a13…')).toBeVisible()
  await expect(page.getByText('session sess_d10dfc2…')).toHaveCount(0)
  await expect(page.getByRole('heading', { name: /^Ready/ })).toBeVisible()
  await expect(page.getByTestId('floor-pilot-ready-pill')).toContainText('Store-green')
  await expect(page.getByText(/Step 3 of 5 — Workers \(writing the code\)/)).toHaveCount(0)
  await expect(page.getByRole('heading', { name: /^Building/ })).toHaveCount(0)
})

test('Floor finished state offers the zip download on the generate surface', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: BLUEPRINT,
        blueprint_approved: true,
        generation: {
          product_id: 'vineyard',
          engine: 'runner',
          inputs_hash: 'abc123',
          output_dir: '/tmp/vineyard',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'vineyard',
        build: {
          state: 'succeeded',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 19, agent_written: 13, templated: 6 },
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: /^Ready/ })).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByText('Finished — 13 artifacts; 6 templated. Download ready.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Download platform (.zip)' })).toBeEnabled()
  await expect(page.getByRole('button', { name: 'Open Your Platforms' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Run pilot checks' })).toHaveCount(0)
})

test('Floor code-cycle SUCCESS is a prototype with Continue to pilot — never Finished', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: BLUEPRINT,
        blueprint_approved: true,
        generation: {
          product_id: 'residential-lettings',
          engine: 'runner',
          inputs_hash: 'b36090a4',
          output_dir: '/tmp/residential-lettings',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'residential-lettings',
        build: {
          state: 'succeeded',
          pilot_ready: false,
          cycle: 'code',
          auto_pilot: false,
          authorship: { artifacts: 24, agent_written: 11, templated: 13 },
        },
      }),
    })
  })
  const continuePosts: Array<ReturnType<typeof postedAction>> = []
  await page.route('**/v1/sessions/sess_e2e_floor/chat', async (route) => {
    const posted = route.request().postDataJSON() as { action?: string; value?: string }
    continuePosts.push(postedAction(posted))
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body:
        sse('generation', {
          summary: 'Opening pilot cycle for residential-lettings on the same workspace/hash.',
          triggered_by: 'chat_llm',
          generation: {
            engine: 'runner',
            product_id: 'residential-lettings',
            triggered_by: 'chat_llm',
          },
        }) + sse('done', ''),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: /^Ready/ })).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByText(/Code-cycle prototype — 11 artifacts; 13 templated. Not yet pilot-ready/)).toBeVisible()
  await expect(page.getByText(/Finished —/)).toHaveCount(0)
  await expect(page.getByText(/Download ready/)).toHaveCount(0)
  await expect(page.getByRole('heading', { name: /Finished/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download prototype (.zip)' })).toBeEnabled()
  await expect(page.getByRole('button', { name: 'Download platform (.zip)' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Run pilot checks' }).click()
  await expect(page.getByText('Opening pilot cycle for residential-lettings')).toBeVisible()
  // The button opens the pilot cycle: the typed run_pilot action (#637),
  // not the resume action and never the word in the message.
  expect(continuePosts).toEqual([typedAction('run_pilot')])
})

test('Your Platforms shows a loading skeleton — never empty-state — while product fetch is in flight', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  let releaseProduct: (() => void) | undefined
  const productGate = new Promise<void>((resolve) => {
    releaseProduct = resolve
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await productGate
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'Vineyard Platform', vertical: 'winery' },
        generation: {
          product_id: 'vineyard',
          engine: 'runner',
          inputs_hash: 'abc123',
          output_dir: '/tmp/vineyard',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'vineyard',
        build: {
          state: 'succeeded',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 19, agent_written: 13, templated: 6 },
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await page.getByRole('button', { name: 'Your Platforms' }).click()
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible()
  await expect(page.getByTestId('loading-skeleton')).toBeVisible()
  await expect(page.getByText('No platform built yet')).toHaveCount(0)
  releaseProduct?.()
  await expect(page.getByRole('heading', { name: 'Vineyard Platform' })).toBeVisible()
  await expect(page.getByTestId('loading-skeleton')).toHaveCount(0)
  await expect(page.getByText('No platform built yet')).toHaveCount(0)
})

test('Your Platforms card title prefers product_name over generic product_id', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'FinanceOps', vertical: 'finance' },
        generation: {
          product_id: 'product',
          engine: 'runner',
          inputs_hash: 'finops123',
          output_dir: '/tmp/product',
          build: {
            state: 'succeeded',
            pilot_ready: true,
            acceptance: { passed: 12, total: 12, ok: true },
            cycle: 'pilot',
            authorship: { artifacts: 10, agent_written: 6, templated: 4 },
          },
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'product',
        build: {
          state: 'succeeded',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 10, agent_written: 6, templated: 4 },
        },
      }),
    })
  })

  await page.goto('/platforms')
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible({
    timeout: 20_000,
  })
  const title = page.getByTestId('platforms-product-title')
  await expect(title).toBeVisible()
  await expect(title).toContainText('FinanceOps')
  await expect(title).toContainText('12/12')
  await expect(title).not.toHaveText(/^\s*product\b/i)
  await expect(page.getByRole('heading', { name: /^product\b/i })).toHaveCount(0)
})

test('Your Platforms shows coder authorship and a zip download', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'Vineyard Platform', vertical: 'winery' },
        generation: {
          product_id: 'vineyard',
          engine: 'runner',
          inputs_hash: 'abc123',
          output_dir: '/tmp/vineyard',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'vineyard',
        build: {
          state: 'succeeded',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 19, agent_written: 13, templated: 6 },
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await page.getByRole('button', { name: 'Your Platforms' }).click()
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Vineyard Platform' })).toBeVisible()
  await expect(page.getByText('runner', { exact: true })).toBeVisible()
  await expect(page.getByText('Finished — 13 artifacts; 6 templated')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toBeEnabled()
  await expect(page.getByRole('button', { name: 'Continue to pilot on Factory Floor' })).toHaveCount(0)
})

test('Your Platforms code-cycle SUCCESS is a prototype — never Finished', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'Cerebrum Residential Lettings Hub', vertical: 'lettings' },
        generation: {
          product_id: 'residential-lettings',
          engine: 'runner',
          inputs_hash: 'b36090a4',
          output_dir: '/tmp/residential-lettings',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'residential-lettings',
        build: {
          state: 'succeeded',
          pilot_ready: false,
          cycle: 'code',
          auto_pilot: false,
          authorship: { artifacts: 24, agent_written: 11, templated: 13 },
        },
      }),
    })
  })

  await page.goto('/platforms')
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByRole('heading', { name: 'Cerebrum Residential Lettings Hub' })).toBeVisible()
  await expect(
    page.getByText('Code-cycle prototype — 11 artifacts; 13 templated. Not yet pilot-ready'),
  ).toBeVisible()
  await expect(page.getByText(/Finished —/)).toHaveCount(0)
  await expect(page.getByText(/Download ready/)).toHaveCount(0)
  await expect(page.getByTestId('platforms-pilot-ready-pill')).toHaveCount(0)
  await expect(page.getByTestId('platforms-prototype-pill')).toContainText('Code-cycle prototype')
  await expect(page.getByRole('button', { name: 'Download code-cycle prototype (.zip)' })).toBeEnabled()
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Continue to pilot on Factory Floor' })).toBeEnabled()
})

test('Your Platforms shows Pilot suite failed — never a success Download — when TESTER is red', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'Cerebrum Residential Lettings Hub', vertical: 'lettings' },
        generation: {
          product_id: 'residential-lettings',
          engine: 'runner',
          inputs_hash: 'b36090a4',
          output_dir: '/tmp/residential-lettings',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'residential-lettings',
        build: {
          state: 'failed',
          cycle: 'pilot',
          outcome: 'FAILED_BUDGET_SPENT',
          pilot_ready: false,
          detail:
            'rework budget of 3 exhausted; TESTER gate still failing: PRODUCT (pilot-marked suite): suite is red',
          findings: ['FAILED tests/test_smoke.py::test_every_capability_executes_end_to_end'],
        },
      }),
    })
  })

  await page.goto('/platforms')
  await expect(page.getByTestId('platforms-failed-pill')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByTestId('platforms-failed-badge')).toContainText(/Build failed/)
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toHaveCount(0)
  const refused = page.getByRole('button', { name: 'Download as-is (failed gates)' })
  await expect(refused).toBeVisible()
  await expect(refused).toBeEnabled()
  await expect(page.getByTestId('platforms-lead')).toContainText(/Build failed — no certified download/)
  await expect(page.getByTestId('platforms-lead')).not.toContainText(/Download the export/)
  await expect(page.getByText(/Download the export and launch it anywhere/i)).toHaveCount(0)
})

test('Your Platforms refuses gold Download when CLI-failed keep-path is below the authorship floor', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'VetCare Hub', vertical: 'veterinary-care' },
        generation: {
          product_id: 'veterinary-care',
          engine: 'runner',
          inputs_hash: 'vetcarehash',
          output_dir: '/tmp/veterinary-care',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'veterinary-care',
        build: {
          state: 'succeeded',
          outcome: 'SUCCESS',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 24, agent_written: 1, templated: 23, action_py: 1 },
          level_grade: {
            level: 'FOUNDING_CUSTOMER_READY',
            founding_customer_ready: true,
            pilot_ready: true,
            acceptance: { passed: 12, total: 12, ok: true },
            three_gate: { CODE: 'PASS', PRODUCT: 'PASS', STORE: 'PASS' },
          },
          coder_receipt: {
            ok: false,
            blocker: 'FACTORY_CODE_CLI_FAILED',
            detail: 'FACTORY_CODE_CLI_FAILED: CLI exited 1',
          },
        },
      }),
    })
  })

  await page.goto('/platforms')
  await expect(page.getByTestId('platforms-prototype-pill')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByTestId('platforms-prototype-pill')).toHaveText('Code-green (prototype)')
  await expect(page.getByText('Founding-customer-ready', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toHaveCount(0)
  const refused = page.getByRole('button', { name: 'Export (.zip) — below full-pilot authorship floor' })
  await expect(refused).toBeVisible()
  await expect(refused).toBeDisabled()
  await expect(page.getByTestId('platforms-lead')).toContainText(/full-pilot floor/)
  await expect(page.getByTestId('platforms-lead')).not.toContainText(/Download the export/)
})

test('Floor refuses gold Download when CLI-billing keep-path is below the authorship floor', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'VetCare Hub', vertical: 'veterinary-care' },
        blueprint_approved: true,
        generation: {
          product_id: 'veterinary-care',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'veterinary-care',
        build: {
          state: 'succeeded',
          outcome: 'SUCCESS',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 24, agent_written: 1, templated: 23, action_py: 1 },
          level_grade: {
            level: 'FOUNDING_CUSTOMER_READY',
            founding_customer_ready: true,
            pilot_ready: true,
            acceptance: { passed: 12, total: 12, ok: true },
            three_gate: { CODE: 'PASS', PRODUCT: 'PASS', STORE: 'PASS' },
          },
          coder_receipt: {
            ok: false,
            blocker: 'FACTORY_CODE_CLI_BILLING',
            honesty_class: 'FACTORY_CODE_CLI_FAILED',
            detail: 'FACTORY_CODE_CLI_BILLING: 429 — insufficient balance',
          },
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: /^Ready/ })).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByTestId('floor-prototype-pill')).toHaveText('Code-green (prototype)')
  await expect(page.getByText('Founding-customer-ready', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download platform (.zip)' })).toHaveCount(0)
  // PR-08: a refused certified download is not a button; its reason is visible.
  await expect(page.getByTestId('floor-download-platform')).toHaveCount(0)
  await expect(page.getByTestId('floor-action-note')).toContainText('Not available yet')
})

test('Your Platforms keeps Export on a CLI-failed keep-path that meets the authorship floor', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'VetCare Hub', vertical: 'veterinary-care' },
        generation: {
          product_id: 'veterinary-care',
          engine: 'runner',
          inputs_hash: 'vetcarehash',
          output_dir: '/tmp/veterinary-care',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'veterinary-care',
        build: {
          state: 'succeeded',
          outcome: 'SUCCESS',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 24, agent_written: 6, templated: 18, action_py: 6 },
          level_grade: {
            level: 'STORE_GREEN',
            founding_customer_ready: false,
            pilot_ready: true,
            acceptance: { passed: 12, total: 12, ok: true },
            full_pilot: true,
            three_gate: { CODE: 'PASS', PRODUCT: 'PASS', STORE: 'PASS' },
          },
          coder_receipt: {
            ok: false,
            blocker: 'FACTORY_CODE_CLI_BILLING',
            honesty_class: 'FACTORY_CODE_CLI_FAILED',
            detail: 'FACTORY_CODE_CLI_BILLING: 429 — insufficient balance',
          },
        },
      }),
    })
  })

  await page.goto('/platforms')
  await expect(page.getByTestId('platforms-pilot-ready-pill')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByTestId('platforms-pilot-ready-pill')).toHaveText('Store-green')
  const download = page.getByRole('button', { name: 'Download platform export (.zip)' })
  await expect(download).toBeVisible()
  await expect(download).toBeEnabled()
  await expect(page.getByTestId('platforms-lead')).toContainText(/Download the export/)
})

test('Your Platforms refuses Export when CLI-failed founding claim is not pilot-ready', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'VetCare Hub', vertical: 'veterinary-care' },
        generation: {
          product_id: 'veterinary-care',
          engine: 'runner',
          inputs_hash: 'vetcarehash',
          output_dir: '/tmp/veterinary-care',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'veterinary-care',
        build: {
          state: 'succeeded',
          pilot_ready: false,
          cycle: 'pilot',
          authorship: { artifacts: 24, agent_written: 1, templated: 23 },
          level_grade: {
            level: 'FOUNDING_CUSTOMER_READY',
            founding_customer_ready: true,
            pilot_ready: false,
            three_gate: { CODE: 'PASS', PRODUCT: 'FAIL', STORE: 'NOT_RUN' },
          },
          coder_receipt: {
            ok: false,
            blocker: 'FACTORY_CODE_CLI_FAILED',
            detail: 'FACTORY_CODE_CLI_FAILED: CLI exited 1',
          },
        },
      }),
    })
  })

  await page.goto('/platforms')
  await expect(page.getByTestId('platforms-failed-pill')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText(/FACTORY_CODE_CLI_FAILED: CLI exited 1/)).toBeVisible()
  await expect(page.getByText(/Founding-customer-ready/)).toHaveCount(0)
  await expect(page.getByText(/Finished —/)).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toHaveCount(0)
  const refused = page.getByRole('button', { name: 'Download as-is (failed gates)' })
  await expect(refused).toBeVisible()
  await expect(refused).toBeEnabled()
  await expect(page.getByTestId('platforms-lead')).toContainText(/Build failed — no certified download/)
})

test('Your Platforms sess_45729 0639 thin Store-green never claims founding', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'VetCare Hub', vertical: 'veterinary-care' },
        generation: {
          product_id: 'veterinary-care',
          engine: 'runner',
          inputs_hash: 'vetcarehash',
          output_dir: '/tmp/veterinary-care',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'veterinary-care',
        build: {
          state: 'succeeded',
          outcome: 'SUCCESS',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 24, agent_written: 8, templated: 16 },
          level_grade: {
            level: 'FOUNDING_CUSTOMER_READY',
            founding_customer_ready: true,
            pilot_ready: true,
            acceptance: { passed: 12, total: 12, ok: true },
            three_gate: { CODE: 'PASS', PRODUCT: 'PASS', STORE: 'PASS' },
          },
        },
      }),
    })
  })

  await page.goto('/platforms')
  await expect(page.getByTestId('platforms-pilot-ready-pill')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByTestId('platforms-pilot-ready-pill')).toHaveText('Store-green')
  await expect(page.getByText('Founding-customer-ready', { exact: true })).toHaveCount(0)
  await expect(page.getByText(/Pilot-ready — 8 artifacts; 16 templated/)).toBeVisible()
  await expect(page.getByText(/Store-green — not founding-customer-ready/)).toBeVisible()
  await expect(page.getByText(/Finished —/)).toHaveCount(0)
  const download = page.getByRole('button', { name: 'Download platform export (.zip)' })
  await expect(download).toBeVisible()
  await expect(download).toBeEnabled()
  await expect(page.getByTestId('platforms-lead')).toContainText(/Download the export/)
})

test('Floor sess_45729 0639 thin Store-green never claims founding', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'VetCare Hub', vertical: 'veterinary-care' },
        blueprint_approved: true,
        generation: {
          product_id: 'veterinary-care',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'veterinary-care',
        build: {
          state: 'succeeded',
          outcome: 'SUCCESS',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 24, agent_written: 8, templated: 16 },
          level_grade: {
            level: 'FOUNDING_CUSTOMER_READY',
            founding_customer_ready: true,
            pilot_ready: true,
            acceptance: { passed: 12, total: 12, ok: true },
            three_gate: { CODE: 'PASS', PRODUCT: 'PASS', STORE: 'PASS' },
          },
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: /^Ready/ })).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByTestId('floor-pilot-ready-pill')).toHaveText('Store-green')
  await expect(page.getByText('Founding-customer-ready', { exact: true })).toHaveCount(0)
  await expect(page.getByText(/Pilot-ready — 8 artifacts; 16 templated/)).toBeVisible()
  await expect(page.getByText(/Store-green zip ready — not founding-customer-ready/)).toBeVisible()
  await expect(page.getByText(/Finished —/)).toHaveCount(0)
  const download = page.getByRole('button', { name: 'Download platform (.zip)' })
  await expect(download).toBeVisible()
  await expect(download).toBeEnabled()
})

test('Floor CODE_GREEN level_grade never says Finished or founding-ready', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: BLUEPRINT,
        blueprint_approved: true,
        generation: {
          product_id: 'residential-lettings',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'residential-lettings',
        build: {
          state: 'succeeded',
          pilot_ready: false,
          cycle: 'code',
          authorship: { artifacts: 24, agent_written: 11, templated: 13 },
          level_grade: {
            level: 'CODE_GREEN',
            pilot_ready: false,
            founding_customer_ready: false,
            three_gate: { CODE: 'PASS', PRODUCT: 'NOT_RUN', STORE: 'NOT_RUN' },
          },
        },
      }),
    })
  })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: /^Ready/ })).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByTestId('floor-prototype-pill')).toContainText('Code-green (prototype)')
  await expect(page.getByTestId('floor-gate-product')).toContainText('Pilot tests not run')
  await expect(page.getByText(/Finished —/)).toHaveCount(0)
  await expect(page.getByText(/Download ready/)).toHaveCount(0)
  await expect(page.getByText(/Founding-customer-ready/)).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download platform (.zip)' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download prototype (.zip)' })).toBeEnabled()
})

test('Your Platforms FOUNDING_CUSTOMER_READY shows founding chip and gold export', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: { product_name: 'Cerebrum Residential Lettings Hub', vertical: 'lettings' },
        generation: {
          product_id: 'residential-lettings',
          engine: 'runner',
          inputs_hash: 'b36090a4',
          output_dir: '/tmp/residential-lettings',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'residential-lettings',
        build: {
          state: 'succeeded',
          pilot_ready: true,
          acceptance: { passed: 12, total: 12, ok: true },
          cycle: 'pilot',
          authorship: { artifacts: 28, agent_written: 22, templated: 6 },
          level_grade: {
            level: 'FOUNDING_CUSTOMER_READY',
            pilot_ready: true,
            acceptance: { passed: 12, total: 12, ok: true },
            founding_customer_ready: true,
            three_gate: { CODE: 'PASS', PRODUCT: 'PASS', STORE: 'PASS' },
          },
        },
      }),
    })
  })
  await page.goto('/platforms')
  await expect(page.getByTestId('platforms-pilot-ready-pill')).toContainText('Founding-customer-ready', {
    timeout: 20_000,
  })
  await expect(page.getByTestId('platforms-gate-product')).toContainText('Pilot tests passed')
  await expect(page.getByTestId('platforms-gate-store')).toContainText('Store check passed')
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toBeEnabled()
})

test('Floor and Your Platforms name a pending golden residential_lettings draft — never a gold Download', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: LETTINGS_BLUEPRINT,
        blueprint_approved: false,
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByTestId('bp-drafting-mode')).toHaveText(/golden blueprint/i)
  await expect(page.getByText('Residential Lettings Platform')).toBeVisible()
  await expect(page.locator('.bp-vertical')).toHaveText('residential_lettings')
  await expect(page.locator('.bp-strategy.REUSE')).toHaveCount(2)
  await expect(page.locator('.bp-strategy.COMPOSE')).toHaveCount(2)
  await expect(page.getByRole('button', { name: 'Approve & build' })).toBeEnabled()
  await expectNoGoldFinished(page)

  await page.getByRole('button', { name: 'Your Platforms', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible()
  await expect(page.getByTestId('platforms-empty-state')).toBeVisible()
  await expect(page.getByText('No platform built yet')).toBeVisible()
  await expect(page.getByTestId('platforms-draft-hint')).toContainText(
    'Draft: Residential Lettings Platform (residential_lettings)',
  )
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Building…' })).toHaveCount(0)
})

test('Floor keeps coding chrome after golden lettings Approve before the first status poll', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  let approved = false
  let releaseChat: (() => void) | undefined
  const chatGate = new Promise<void>((resolve) => {
    releaseChat = resolve
  })
  let releaseStatus: (() => void) | undefined
  const statusGate = new Promise<void>((resolve) => {
    releaseStatus = resolve
  })
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(
        approved
          ? {
              blueprint: LETTINGS_BLUEPRINT,
              blueprint_approved: true,
              generation: {
                product_id: 'residential-lettings',
                engine: 'runner',
                triggered_by: 'chat_llm',
              },
            }
          : {
              blueprint: LETTINGS_BLUEPRINT,
              blueprint_approved: false,
            },
      ),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/chat', async (route) => {
    approved = true
    await chatGate
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body:
        sse('generation', {
          summary:
            'The chat LLM started the coding agent. Build started for residential-lettings: the coding agent has taken over the floor and is writing 4 capability(ies).',
          triggered_by: 'chat_llm',
          generation: {
            engine: 'runner',
            product_id: 'residential-lettings',
            triggered_by: 'chat_llm',
          },
        }) + sse('done', ''),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await statusGate
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(LETTINGS_BUILDING),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('button', { name: 'Approve & build' })).toBeEnabled({
    timeout: 20_000,
  })
  await page.getByRole('button', { name: 'Approve & build' }).click()
  await expect(page.getByTestId('floor-coder-takeover')).toBeVisible()
  await expect(page.getByRole('heading', { name: /^Building/ })).toBeVisible()
  await expectNoGoldFinished(page)
  releaseChat?.()
  await expect(page.getByText('coding agent', { exact: true })).toBeVisible()
  await expect(page.getByTestId('floor-coder-takeover')).toBeVisible()
  await expectNoGoldFinished(page)
  releaseStatus?.()
  await expect(page.getByTestId('floor-stepper-caption')).toHaveText('Workers')
  await expect(page.getByRole('heading', { name: /^Building/ })).toBeVisible()
  await expectNoGoldFinished(page)
})

test('Floor 510s coder call inside the 40 min wall stays Building — never STOPPED or Download', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: LETTINGS_BLUEPRINT,
        blueprint_approved: true,
        generation: {
          product_id: 'residential-lettings',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'residential-lettings',
        build: {
          state: 'building',
          cycle: 'pilot',
          pilot_ready: false,
          current_phase: { id: 'WRITER', label: 'Platform manufacturer' },
          phase_index: 3,
          phase_total: 5,
          last_event: 'calling coder LLM for tenancy_application_pipeline',
          last_event_age_s: 510,
          model_call_in_progress: true,
          model_call_deadline_s: 2400,
          stale: true,
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByTestId('floor-coder-takeover')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('heading', { name: /^Building/ })).toBeVisible()
  // PR-12 (L5-14): the running card is one line; the watchdog heartbeat is
  // not on its face. A model call inside the wall still reads as running.
  await expect(page.getByTestId('floor-running-line')).toBeVisible()
  await expect(page.getByRole('heading', { name: /^Stopped/ })).toHaveCount(0)
  await expect(page.getByText(/coder LLM timed out/)).toHaveCount(0)
  await expectNoGoldFinished(page)

  await page.getByRole('button', { name: 'Your Platforms', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible()
  const building = page.getByRole('button', { name: 'Building…' })
  await expect(building).toBeVisible()
  await expect(building).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toHaveCount(0)
})

test('Floor overdue coder call is STOPPED and Platforms refuses export', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: LETTINGS_BLUEPRINT,
        blueprint_approved: true,
        generation: {
          product_id: 'residential-lettings',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        product_id: 'residential-lettings',
        build: {
          state: 'failed',
          cycle: 'pilot',
          pilot_ready: false,
          detail:
            'coder LLM timed out after 510s (deadline 480s) — calling coder LLM for class_and_event_scheduling',
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: /^Stopped/ })).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByRole('button', { name: 'Download platform (.zip)' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Building…' })).toHaveCount(0)

  await page.getByRole('button', { name: 'Your Platforms', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible()
  const refused = page.getByRole('button', { name: 'Download as-is (failed gates)' })
  await expect(refused).toBeVisible()
  await expect(refused).toBeEnabled()
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toHaveCount(0)
})

test('Your Platforms stays Building after golden lettings Approve — never a gold Download', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: LETTINGS_BLUEPRINT,
        blueprint_approved: true,
        generation: {
          product_id: 'residential-lettings',
          engine: 'runner',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })
  await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(LETTINGS_BUILDING),
    })
  })

  await page.goto('/')
  await expect(page.getByTestId('floor-coder-takeover')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('heading', { name: /^Building/ })).toBeVisible()
  await expectNoGoldFinished(page)

  await page.getByRole('button', { name: 'Your Platforms', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible()
  await expect(page.getByTestId('platforms-empty-state')).toHaveCount(0)
  await expect(page.getByText('No platform built yet')).toHaveCount(0)
  await expect(page.getByRole('heading', { name: 'Residential Lettings Platform' })).toBeVisible()
  const building = page.getByRole('button', { name: 'Building…' })
  await expect(building).toBeVisible()
  await expect(building).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Download platform export (.zip)' })).toHaveCount(0)
  await expect(page.getByText(/Finished —/)).toHaveCount(0)
  await expect(page.getByText(/Download ready/)).toHaveCount(0)
})

test('Floor hydrate of a pending draft does not flash a leftover coder-takeover banner', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: BLUEPRINT,
        blueprint_approved: false,
        generation: {
          engine: 'runner',
          product_id: 'old-winery',
          triggered_by: 'chat_llm',
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('Vineyard Platform')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve & build' })).toBeEnabled()
  await expect(page.getByRole('status')).toHaveCount(0)
  await expect(page.getByPlaceholder(/Try:/)).toBeEnabled()
})

test('Subscription and Account render plan and verified email', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })

  await page.getByRole('button', { name: 'Subscription' }).click()
  await expect(page.getByRole('heading', { name: 'Subscription' })).toBeVisible()
  expect(new URL(page.url()).pathname).toBe('/subscription')
  await expect(page.getByText('Trial days left')).toBeVisible()
  await expect(page.getByText('trialing')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Upgrade' })).toBeEnabled()
  await expect(page.getByText(/being connected/i)).toHaveCount(0)
  await expect(page.getByText(/Payments are not connected on this deployment yet/i)).toBeVisible()
  const trialCard = page.locator('.plan-card[data-plan="trial"]')
  const factoryCard = page.locator('.plan-card[data-plan="factory"]')
  await expect(trialCard).toBeVisible()
  await expect(trialCard).toHaveAttribute('aria-current', 'true')
  await expect(trialCard.getByText('Current')).toBeVisible()
  await expect(factoryCard).toBeVisible()
  await expect(factoryCard).not.toHaveAttribute('aria-current', 'true')
  await expect(factoryCard.getByText('Current')).toHaveCount(0)

  await page.getByRole('button', { name: 'Account' }).click()
  await expect(page.getByRole('heading', { name: 'Account' })).toBeVisible()
  expect(new URL(page.url()).pathname).toBe('/account')
  await expect(page.getByText('e2e.floor@factory.dev')).toBeVisible()
  await expect(page.getByText('Yes')).toBeVisible()
  await expect(page.getByText('acct_e2e_floor')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Send password reset' })).toBeEnabled()
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
})

test('paused Factory access hard-disables Floor Send and does not offer Approve & build', async ({
  page,
}) => {
  await mockVerifiedFactory(page, { entitled: false, trial_days_left: 0 })
  await page.unroute('**/v1/sessions/sess_e2e_floor/product')
  await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        blueprint: BLUEPRINT,
        blueprint_approved: false,
      }),
    })
  })
  let chatPosts = 0
  await page.route('**/v1/sessions/sess_e2e_floor/chat', async (route) => {
    chatPosts += 1
    await route.fulfill({ status: 500, body: 'should not send' })
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('Vineyard Platform')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Send' })).toBeDisabled()
  await expect(page.getByPlaceholder('Factory access is paused')).toBeDisabled()
  await expect(page.getByText('Factory access is paused.')).toBeVisible()
  await expect(page.getByRole('button', { name: /Approve & build/ })).toHaveCount(0)
  expect(chatPosts).toBe(0)

  await page.getByRole('button', { name: 'Subscription' }).click()
  await expect(page.getByText('Paused')).toBeVisible()
  await expect(page.getByText('expired')).toBeVisible()
  await expect(page.getByText('trialing')).toHaveCount(0)
  await expect(page.getByText('Trial days left')).toHaveCount(0)
  await expect(page.locator('.plan-card[data-plan="trial"]')).toHaveAttribute('aria-current', 'true')
})

test('Factory / Active subscription does not present Trial as a second current plan', async ({
  page,
}) => {
  await mockVerifiedFactory(page, {
    plan: 'factory',
    subscription_status: 'active',
    entitled: true,
  })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await page.getByRole('button', { name: 'Subscription' }).click()
  await expect(page.getByRole('heading', { name: 'Subscription' })).toBeVisible()
  await expect(page.locator('.kv dt', { hasText: 'Plan' }).locator('+ dd')).toHaveText('factory')
  await expect(page.locator('.kv dt', { hasText: 'Status' }).locator('+ dd')).toHaveText('active')
  await expect(page.locator('.plan-card[data-plan="trial"]')).toHaveCount(0)
  const factoryCard = page.locator('.plan-card[data-plan="factory"]')
  await expect(factoryCard).toHaveAttribute('aria-current', 'true')
  await expect(factoryCard.getByText('Current')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Upgrade' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Manage billing' })).toBeVisible()
  await expect(page.getByText(/Payments are not connected on this deployment yet/i)).toBeVisible()
  await expect(page.getByText(/Upgrade still says so/i)).toHaveCount(0)
  await expect(page.getByText(/Your current access is unaffected/i)).toBeVisible()
})

test('Account Send password reset posts forgot-password for the signed-in email', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  const forgotPosts: { email?: string }[] = []
  await page.route('**/v1/auth/forgot-password', async (route) => {
    const posted = route.request().postDataJSON() as { email?: string }
    forgotPosts.push(posted)
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        message: 'If the email is registered, a reset link follows.',
      }),
    })
  })
  await page.goto('/account')
  await expect(page.getByRole('heading', { name: 'Account' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('e2e.floor@factory.dev')).toBeVisible()
  await page.getByRole('button', { name: 'Send password reset' }).click()
  await expect(page.getByText('If the email is registered, a reset link follows.')).toBeVisible()
  expect(forgotPosts).toEqual([{ email: 'e2e.floor@factory.dev' }])
  await expect(page.getByRole('heading', { name: 'Account' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Sign in' })).toHaveCount(0)
})

test('signed-in reset-password deep-link shows the choose-new-password form', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  const resetPosts: { token?: string; new_password?: string }[] = []
  await page.route('**/v1/auth/reset-password', async (route) => {
    resetPosts.push(route.request().postDataJSON() as { token?: string; new_password?: string })
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        message: 'Password updated — sign in again (all previous sessions were closed).',
      }),
    })
  })
  await page.goto('/reset-password?token=cdr_from_email')
  await expect(page.getByRole('heading', { name: 'Choose a new password' })).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByText('Choose a new password to finish the reset.')).toBeVisible()
  await expect(page.getByPlaceholder('reset token')).toHaveValue('cdr_from_email')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toHaveCount(0)
  expect(new URL(page.url()).pathname).toBe('/reset-password')
  await page.getByPlaceholder('new password (8+ characters)').fill('new-pass-456')
  await page.getByRole('button', { name: 'Update password' }).click()
  await expect(
    page.getByText('Password updated — sign in again (all previous sessions were closed).'),
  ).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
  expect(new URL(page.url()).pathname).toBe('/login')
  expect(resetPosts).toEqual([{ token: 'cdr_from_email', new_password: 'new-pass-456' }])
})

test('Account change password posts current and new password', async ({ page }) => {
  await mockVerifiedFactory(page)
  const changePosts: { current_password?: string; new_password?: string }[] = []
  await page.route('**/v1/auth/change-password', async (route) => {
    changePosts.push(
      route.request().postDataJSON() as { current_password?: string; new_password?: string },
    )
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        message: 'Password updated. Other sessions were signed out.',
      }),
    })
  })
  await page.goto('/account')
  await expect(page.getByRole('heading', { name: 'Account' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('heading', { name: 'Change password' })).toBeVisible()
  await page.getByPlaceholder('current password').fill('old-pass-123')
  await page.getByPlaceholder('new password (8+ characters)').fill('new-pass-456')
  await page.getByPlaceholder('confirm new password').fill('new-pass-456')
  await page.getByRole('button', { name: 'Change password' }).click()
  await expect(page.getByText('Password updated. Other sessions were signed out.')).toBeVisible()
  expect(changePosts).toEqual([{ current_password: 'old-pass-123', new_password: 'new-pass-456' }])
  await expect(page.getByRole('button', { name: 'Send password reset' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Sign in' })).toHaveCount(0)
})

test('signed-in /login and /register stay on Floor with a one-line notice', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.goto('/login')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('Already signed in.')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Sign in' })).toHaveCount(0)
  expect(new URL(page.url()).pathname).toBe('/')

  await page.goto('/register')
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('Already signed in.')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Create your account' })).toHaveCount(0)
  expect(new URL(page.url()).pathname).toBe('/')
})

test('deep links /account /subscription /platforms render the matching views', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.goto('/account')
  await expect(page.getByRole('heading', { name: 'Account' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('heading', { name: 'Factory Floor' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Account' })).toHaveAttribute('aria-current', 'page')
  expect(new URL(page.url()).pathname).toBe('/account')

  await page.goto('/subscription')
  await expect(page.getByRole('heading', { name: 'Subscription' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('button', { name: 'Subscription' })).toHaveAttribute(
    'aria-current',
    'page',
  )
  expect(new URL(page.url()).pathname).toBe('/subscription')

  await page.goto('/platforms')
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByRole('button', { name: 'Your Platforms' })).toHaveAttribute(
    'aria-current',
    'page',
  )
  expect(new URL(page.url()).pathname).toBe('/platforms')
})

test('narrow viewport keeps nav icons and accessible labels (no blank pills)', async ({ page }) => {
  await mockVerifiedFactory(page)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/subscription')
  await expect(page.getByRole('heading', { name: 'Subscription' })).toBeVisible({ timeout: 20_000 })

  const nav = page.getByRole('navigation', { name: 'Factory navigation' })
  await expect(nav).toBeVisible()
  for (const label of ['Factory Floor', 'Your Platforms', 'Subscription', 'Account']) {
    const btn = page.getByRole('button', { name: label })
    await expect(btn).toBeVisible()
    await expect(btn.locator('.nav-icon')).toBeVisible()
    const box = await btn.boundingBox()
    expect(box).not.toBeNull()
    expect((box?.width ?? 0) > 0 && (box?.height ?? 0) > 0).toBeTruthy()
    const text = (await btn.innerText()).trim()
    expect(text.length).toBeGreaterThan(0)
    // UI revamp PR-02 (L1-21): a phone tab is a real target and its label is whole.
    expect(box?.width ?? 0).toBeGreaterThanOrEqual(72)
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(48)
    const cut = await btn
      .locator('.nav-label-short')
      .evaluate((el) => el.scrollWidth > el.clientWidth)
    expect(cut, `${label} label is cut`).toBe(false)
  }
  await expect(page.getByRole('button', { name: 'Subscription' })).toHaveAttribute(
    'aria-current',
    'page',
  )
})

test('Floor and Platforms name FACTORY_CODE_CLI_CREDENTIALS_MISSING from /health', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/health')
  await page.route('**/health', async (route) => {
    if (new URL(route.request().url()).pathname !== '/health') {
      await route.fallback()
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        status: 'ok',
        factory_code_cli: {
          available: true,
          credentials_file_present: false,
          requires_kimi_credentials: true,
          blocker: 'FACTORY_CODE_CLI_CREDENTIALS_MISSING',
        },
      }),
    })
  })

  await page.goto('/')
  const floorBanner = page.getByTestId('floor-factory-cli-status')
  await expect(floorBanner).toBeVisible({ timeout: 20_000 })
  await expect(floorBanner).toContainText('Coding agent credentials missing')
  await expect(floorBanner).toContainText('FACTORY_CODE_CLI_CREDENTIALS_MISSING')
  await expect(floorBanner).toContainText('DEEPSEEK_API_KEY')
  await expect(floorBanner).toContainText('FACTORY_CODEWHALE_WRITER')

  await page.getByRole('button', { name: 'Your Platforms', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible()
  const platformsBanner = page.getByTestId('platforms-factory-cli-status')
  await expect(platformsBanner).toBeVisible()
  await expect(platformsBanner).toContainText('FACTORY_CODE_CLI_CREDENTIALS_MISSING')
  await expect(platformsBanner).toContainText('DEEPSEEK_API_KEY')
  await expect(page.getByTestId('platforms-lead')).not.toContainText(/Download the export/)
})

test('Floor and Platforms show no CLI blocker when the CodeWhale worker is the executor', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/health')
  await page.route('**/health', async (route) => {
    if (new URL(route.request().url()).pathname !== '/health') {
      await route.fallback()
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        status: 'ok',
        factory_code_cli: {
          available: true,
          credentials_file_present: false,
          requires_kimi_credentials: false,
          requires_cli: false,
        },
      }),
    })
  })

  await page.goto('/')
  await expect(page.getByTestId('floor-factory-cli-status')).toHaveCount(0)
  await expect(page.getByText(/FACTORY_CODE_CLI_CREDENTIALS_MISSING/)).toHaveCount(0)
  await expect(page.getByText(/Coding agent credentials missing/)).toHaveCount(0)

  await page.getByRole('button', { name: 'Your Platforms', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible()
  await expect(page.getByTestId('platforms-factory-cli-status')).toHaveCount(0)
  await expect(page.getByText(/FACTORY_CODE_CLI_CREDENTIALS_MISSING/)).toHaveCount(0)
})

test('Floor and Platforms name FACTORY_CODE_CLI_NO_MODEL from /health', async ({
  page,
}) => {
  await mockVerifiedFactory(page)
  await page.unroute('**/health')
  await page.route('**/health', async (route) => {
    if (new URL(route.request().url()).pathname !== '/health') {
      await route.fallback()
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        status: 'ok',
        factory_code_cli: {
          available: true,
          credentials_file_present: true,
          default_model_configured: false,
          requires_kimi_credentials: true,
          blocker: 'FACTORY_CODE_CLI_NO_MODEL',
        },
      }),
    })
  })

  await page.goto('/')
  const floorBanner = page.getByTestId('floor-factory-cli-status')
  await expect(floorBanner).toBeVisible({ timeout: 20_000 })
  await expect(floorBanner).toContainText('Coding agent has no model')
  await expect(floorBanner).toContainText('FACTORY_CODE_CLI_NO_MODEL')
  await expect(floorBanner).toContainText('default_model')
  await expect(page.getByText(/CODING AGENT HAS TAKEN OVER/i)).toHaveCount(0)

  await page.getByRole('button', { name: 'Your Platforms', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Your Platforms' })).toBeVisible()
  const platformsBanner = page.getByTestId('platforms-factory-cli-status')
  await expect(platformsBanner).toBeVisible()
  await expect(platformsBanner).toContainText('FACTORY_CODE_CLI_NO_MODEL')
  await expect(page.getByTestId('platforms-lead')).not.toContainText(/Download the export/)
})

/*
 * Grader findings on the card face at phone width, in the spec CI runs. The
 * rows come from the phone fixtures, which a backend drift test holds to what
 * grader_findings.finding_row writes for each quote (review questions and
 * function-grade error rows in the grader's real shapes included).
 */
test.describe('grader findings on the card face at 360x780', () => {
  test.use({ viewport: { width: 360, height: 780 }, hasTouch: true, isMobile: true })

  for (const [state, count] of [
    ['grader-sent-back', 3],
    ['grader-refused', 6],
  ] as const) {
    test(`${state}: plain words, no machine text, inside the screen`, async ({ page }) => {
      await mockFloorStates(page)
      await page.goto(`/floor/${FLOOR_SID[state]}`)
      const box = page.getByTestId('floor-grader-findings')
      await expect(box).toBeVisible()
      await expect(box.getByTestId('floor-grader-finding')).toHaveCount(count)
      const text = (await box.textContent()) ?? ''
      for (const machine of ['FAIL', 'function_check', '.py', 'NOT_CERTIFIED', 'route:', 'screen:', '/v1/', '_', 'KeyError', "'"]) {
        expect(text).not.toContain(machine)
      }
      const rights = await box.locator('li').evaluateAll((els) => els.map((e) => e.getBoundingClientRect().right))
      for (const r of rights) expect(r).toBeLessThanOrEqual(360)
    })
  }
})

// ---- the flow engine's build, drawn with the same build screen -------------

const FLOW_WORDS = JSON.parse(
  readFileSync(new URL('../src/flowStepNames.json', import.meta.url), 'utf-8'),
) as {
  steps: Record<string, { label: string; running: string }>
  faces: { building: string; ready: string }
  stops: { plan_blocked: { check: Record<string, string> } }
  actions: Record<string, { label: string; disabled_reason: string }>
}

const FLOW_BASE = {
  ok: true,
  build_id: 'b'.repeat(32),
  level: 'prototype',
  steps_total: 9,
  qa_budget: 2,
  product_name: 'Bakery Orders',
  chat_brief: { level: 'prototype', features: [{ text: 'take bakery orders' }] },
  artifact_link: null,
  unreadable: [],
}

function flowEntries(steps: [number, string][]) {
  return steps.map(([step, status]) => ({ step, status, files: [{ file: 'f', sha256: 'a'.repeat(64) }] }))
}

const PLANNED: [number, string][] = [
  [2, 'written'],
  [3, 'written'],
  [4, 'written'],
]

const FLOW_RUNNING_5 = {
  ...FLOW_BASE,
  outcome: 'running',
  steps: flowEntries(PLANNED),
  running_step: 5,
  steps_done: 4,
  started_at: new Date().toISOString(),
  last_event_at: new Date().toISOString(),
  stop: null,
  actions: ['check_again'],
}

// Every tag a feature can carry, a long name and one long unbroken word.
const FLOW_ORDER = {
  product_name: 'Bakery Orders and Deliveries Across All Branches',
  level: 'prototype',
  summary: 'Orders from every branch in one place.',
  capabilities: [
    {
      id: 'record_corrections_with_history',
      description: 'A date, an amount or a wrong branch can be corrected where it was entered, and the old value is kept.',
      origin: 'architect',
      blocks: [{ block_id: 'a', usage: 'partial' }, { block_id: 'b', usage: 'whole' }, { block_id: 'c', usage: 'partial' }],
    },
    { id: 'orders', description: 'reference '.concat('0123456789'.repeat(12)), origin: 'user', blocks: [{ block_id: 'a', usage: 'whole' }] },
  ],
}

const FLOW_PLAN_BLOCKED = {
  ...FLOW_BASE,
  outcome: 'plan_blocked',
  steps: flowEntries([...PLANNED, [5, 'plan_blocked']]),
  running_step: null,
  steps_done: 4,
  blocked_reason: 'off_track',
  restart_suggestion: 'Start with the order page.',
  actions: ['check_again', 'start_over'],
  stop: {
    kind: 'plan_blocked',
    step: '5',
    step_index: 5,
    steps_total: 9,
    steps_done: 4,
    fix_rounds: 0,
    blocked_reason: 'off_track',
    failed_checks: [],
    error_class: null,
    technical: { code: 'plan_blocked', reason_chain: ['plan_blocked', 'off_track'], message: '' },
  },
}

const FLOW_STORE_GREEN = {
  ...FLOW_BASE,
  outcome: 'store_green',
  steps: flowEntries([...PLANNED, [5, 'approved'], [6, 'written'], [7, 'BUILT'], [8, 'PASS'], [9, 'STORE_GREEN']]),
  running_step: null,
  steps_done: 9,
  gate: { status: 'STORE_GREEN', checks: [] },
  stop: null,
  actions: ['check_again', 'start_over'],
}

const FLOW_RUNS = [
  { title: 'running then blocked at the plan review', end: FLOW_PLAN_BLOCKED, heading: /Stopped at step 5 of 9/ },
  { title: 'running then store green', end: FLOW_STORE_GREEN, heading: /Ready/ },
]

for (const width of [320, 360, 390]) {
  test(`the features of a flow build stay inside the screen at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 780 })
    await mockVerifiedFactory(page)
    await page.unroute('**/v1/sessions/sess_e2e_floor/product')
    const generation = { engine: 'flow', output_dir: '/flow', build_id: FLOW_BASE.build_id, level: 'prototype', chat_brief: FLOW_BASE.chat_brief }
    const answer = (body: unknown) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
    await page.route('**/v1/sessions/sess_e2e_floor/product', (r) => r.fulfill(answer({ build_engine: 'flow', generation })))
    await page.route('**/v1/sessions/sess_e2e_floor/product/flow-status', (r) =>
      r.fulfill(answer({ ...FLOW_RUNNING_5, order: FLOW_ORDER })),
    )
    await page.goto('/')
    const card = page.getByTestId('flow-order-card')
    await expect(card.locator('.bp-strategy')).toHaveCount(5)
    await card.locator('.bp-cap-desc').first().scrollIntoViewIfNeeded()
    const seen = await page.evaluate(() => {
      const wide = document.documentElement.clientWidth
      const outside = [...document.querySelectorAll('.floor *')]
        .filter((e) => e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().right > wide + 1)
        .map((e) => (e as HTMLElement).className || e.tagName)
      const slides = [document.scrollingElement as Element, document.querySelector('[data-testid="floor-stream"]') as Element]
        .map((e) => e.scrollWidth - e.clientWidth)
      const cards = [...document.querySelectorAll('[data-testid="flow-order-cap"]')]
      const spilled = cards.flatMap((li) =>
        [...li.querySelectorAll('*')].filter((e) => e.getBoundingClientRect().right > li.getBoundingClientRect().right).map((e) => e.textContent),
      )
      const heights = [...document.querySelectorAll('.bp-cap-head .bp-strategy')].map((e) => e.getClientRects().length)
      return { outside, slides, spilled, heights }
    })
    expect(seen.outside).toEqual([])
    expect(seen.spilled).toEqual([])
    expect(Math.max(...seen.slides)).toBeLessThanOrEqual(1)
    expect(seen.heights).toEqual([1, 1, 1, 1, 1])
  })
}

for (const run of FLOW_RUNS) {
  test(`a flow build draws the old build screen: ${run.title}`, async ({ page }) => {
    await mockVerifiedFactory(page)
    await page.unroute('**/v1/sessions/sess_e2e_floor/product')
    await page.route('**/v1/sessions/sess_e2e_floor/product', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          build_engine: 'flow',
          generation: {
            engine: 'flow',
            output_dir: '/flow',
            build_id: FLOW_BASE.build_id,
            level: 'prototype',
            chat_brief: FLOW_BASE.chat_brief,
          },
        }),
      })
    })
    // The server answers "running" until the test has seen the running card,
    // then the end state (a count of reads would race React's dev double effect).
    let reads = 0
    let ended = false
    await page.route('**/v1/sessions/sess_e2e_floor/product/flow-status', async (route) => {
      reads += 1
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(ended ? run.end : FLOW_RUNNING_5),
      })
    })
    // A flow build never reads the old engine's status or sends its typed chat actions.
    let oldReads = 0
    await page.route('**/v1/sessions/sess_e2e_floor/product/build-status', async (route) => {
      oldReads += 1
      await route.fulfill({ status: 404, body: '{}' })
    })
    let chatPosts = 0
    await page.route('**/v1/sessions/sess_e2e_floor/chat', async (route) => {
      chatPosts += 1
      await route.fulfill({ status: 200, contentType: 'text/event-stream', body: sse('done', '') })
    })

    await page.goto('/')
    await expect(page.getByTestId('flow-build-panel')).toBeVisible({ timeout: 20_000 })
    await expect(page.getByTestId('floor-build-state')).toContainText('Building at step 5 of 9')
    await expect(page.getByTestId('floor-build-sentence')).toHaveText(FLOW_WORDS.faces.building)
    await expect(page.getByTestId('floor-running-line')).toContainText(FLOW_WORDS.steps['5'].running)
    await expect(page.getByTestId('floor-stepper-name')).toHaveText(Object.values(FLOW_WORDS.steps).map((s) => s.label))
    await expect(page.getByTestId('floor-coder-stop')).toBeDisabled()
    await expect(page.getByTestId('floor-coder-takeover')).toContainText(FLOW_WORDS.actions.stop.disabled_reason)
    await expect(page.getByPlaceholder(/coding agent has taken over/i)).toBeDisabled()

    ended = true
    await expect(page.getByTestId('floor-build-state')).toContainText(run.heading, { timeout: 15_000 })
    if (run.end === FLOW_PLAN_BLOCKED) {
      await expect(page.getByTestId('floor-build-sentence')).toContainText(FLOW_WORDS.stops.plan_blocked.check.off_track)
      await expect(page.getByTestId('floor-build-sentence')).toContainText('Start with the order page.')
      await expect(page.getByTestId('floor-try-again')).toBeDisabled()
    } else {
      await expect(page.getByTestId('floor-build-sentence')).toHaveText(FLOW_WORDS.faces.ready)
      await expect(page.getByTestId('floor-product-title')).toHaveText('Bakery Orders')
      await expect(page.getByTestId('floor-download-platform')).toBeDisabled()
    }
    const face = await page.getByTestId('floor-coder-takeover').evaluate((el) => {
      const clone = el.cloneNode(true) as HTMLElement
      clone.querySelectorAll('[data-testid="floor-tech-detail"]').forEach((n) => n.remove())
      return clone.textContent ?? ''
    })
    expect(face).not.toMatch(/plan_blocked|off_track|store_green|STORE_GREEN|None|undefined/)
    await expect(page.getByPlaceholder(/coding agent has taken over/i)).toHaveCount(0)
    const settled = reads
    await page.waitForTimeout(4_000)
    expect(reads).toBe(settled)
    expect(oldReads).toBe(0)
    expect(chatPosts).toBe(0)
  })
}
