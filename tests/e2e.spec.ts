import { test, expect, type Page } from "@playwright/test";

const ACT_ROOT = "/acts/indian-contract-act-1872";
const S25_PATH = "/acts/indian-contract-act-1872/section-25";
const S2_PATH = "/acts/indian-contract-act-1872/section-2";
const CL_D_PATH = "/acts/indian-contract-act-1872/section-2/clause-d";
const CASE_PATH = "/cases/mohori-bibee-v-dharmodas-ghose";

const pageErrors = new WeakMap<Page, string[]>();

test.beforeEach(async ({ page }) => {
  const errors: string[] = [];
  pageErrors.set(page, errors);
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));
});

test.afterEach(async ({ page }) => {
  const errors = pageErrors.get(page) ?? [];
  expect(errors, `console/page errors: ${errors.join(" | ")}`).toEqual([]);
});

function isDesktop(testInfo: { project: { name: string } }): boolean {
  return testInfo.project.name === "desktop-chromium";
}

async function waitForHydration(page: Page) {
  await page.waitForFunction(
    () => {
      const islands = Array.from(document.querySelectorAll("astro-island"));
      return islands.length > 0 && islands.every((island) => !island.hasAttribute("ssr"));
    },
    undefined,
    { timeout: 15000 }
  );
}

async function activeRelease(page: Page): Promise<string> {
  const response = await page.request.get("/api/acts/IN_CEN_1872_09/manifest");
  if (!response.ok()) return "";
  const data = (await response.json()) as { release_id?: string };
  return data.release_id ?? "";
}

async function expectNoHorizontalOverflow(page: Page, maxWidth = 390) {
  const metrics = await page.evaluate(() => ({
    documentWidth: document.documentElement.scrollWidth,
    bodyWidth: document.body.scrollWidth,
  }));
  expect(metrics.documentWidth).toBeLessThanOrEqual(maxWidth);
  expect(metrics.bodyWidth).toBeLessThanOrEqual(maxWidth);
}

test("raw HTML no-JS gate: Section 25 completeness, SEO, JSON-LD, Connected Nodes", async ({ page, request, browser }) => {
  const response = await request.get(S25_PATH, { failOnStatusCode: false });
  expect(response.status()).toBe(200);
  const html = await response.text();

  // Complete Section 25 including all clauses, explanations, and illustrations (a)-(g).
  const required = [
    "25. Agreement without consideration",
    "(1) it is expressed in writing and registered",
    "(2) it is a promise to compensate, wholly or in part",
    "(3) it is a promise, made in writing and signed",
    "Explanation 1.—Nothing in this section shall affect the validity",
    "Explanation 2.—An agreement to which the consent of the promisor is freely given",
    "(a) A promises, for no consideration, to give to B Rs. 1,000.",
    "(b) A, for natural love and affection, promises to give his son, B, Rs. 1,000.",
    "(c) A finds B’s purse and gives it to him.",
    "(d) A supports B’s infant son.",
    "(e) A owes B Rs. 1,000, but the debt is barred by the Limitation Act.",
    "(f) A agrees to sell a horse worth Rs. 1,000 for Rs. 10. A’s consent to the agreement was freely given.",
    "(g) A agrees to sell a horse worth Rs. 1,000 for Rs. 10. A denies that his consent to the agreement was freely given.",
    "The inadequacy of the consideration is a fact which the Court should take into account",
  ];
  for (const snippet of required) {
    expect(html, `missing: ${snippet}`).toContain(snippet);
  }

  expect(html).toContain(`<link rel="canonical" href="https://lexgraph.in${S25_PATH}">`);
  expect(html).toMatch(/<meta name="description" content="[^"]+"/);
  expect(html).not.toContain("UNREVIEWED_EDITORIAL_S25");
  expect(html).not.toContain("UNREVIEWED FIXTURE");
  expect(html).not.toContain("UNREVIEWED");

  const ldMatch = html.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/);
  expect(ldMatch, "JSON-LD script missing").not.toBeNull();
  const ldRaw = ldMatch![1];
  expect(ldRaw).not.toContain("<");
  const ld = JSON.parse(ldRaw);
  const types = (ld["@graph"] as Array<Record<string, unknown>>).map((node) => node["@type"]);
  expect(types).toContain("Legislation");
  expect(types).toContain("BreadcrumbList");

  // Crawlable Connected Nodes links in raw HTML.
  expect(html).toMatch(/<a href="\/acts\/indian-contract-act-1872[^"]*"/);

  // No-JS browser rendering still exposes the text and metadata.
  const context = await browser.newContext({ javaScriptEnabled: false, viewport: { width: 1440, height: 900 } });
  const noJsPage = await context.newPage();
  await noJsPage.goto(S25_PATH);
  await expect(noJsPage.locator("h1")).toContainText("Agreement without consideration");
  await expect(noJsPage.locator("body")).toContainText("The inadequacy of the consideration is a fact");
  await expect(noJsPage.locator("body")).toContainText("Explanation 2.—An agreement");
  expect(await noJsPage.locator("a[href^='/acts/']").count()).toBeGreaterThan(0);
  expect((await noJsPage.locator("meta[name='description']").getAttribute("content"))?.length).toBeGreaterThan(20);
  expect(await noJsPage.locator("main details.rp-dropbox").count()).toBeGreaterThanOrEqual(5);
  expect(await noJsPage.content()).not.toContain("UNREVIEWED");
  await context.close();
  await page.goto(S25_PATH);
});

test("root Act page and Section 1 redirect", async ({ page, request }, testInfo) => {
  test.skip(!isDesktop(testInfo), "desktop coverage");

  const redirect = await request.get(`${ACT_ROOT}/section-1`, { maxRedirects: 0, failOnStatusCode: false });
  expect([301, 308]).toContain(redirect.status());
  expect(redirect.headers()["location"]).toBe(ACT_ROOT);

  await page.goto(ACT_ROOT);
  const html = await page.content();
  expect(html).toContain("Basic Legislative History");
  expect(html).toContain("Section 1");
  expect(html).not.toMatch(/statutory\s+essence/i);
  expect(html).not.toMatch(/key\s+legal\s+takeaways/i);

  await page.getByRole("button", { name: "Expand All" }).click();
  const details = page.locator("main details.rp-dropbox");
  expect(await details.evaluateAll((els) => els.every((el) => (el as HTMLDetailsElement).open))).toBe(true);
  await expect(page.locator("body")).toContainText("Short title.—This Act may be called the Indian Contract Act, 1872.");
  await expect(page.locator("body")).toContainText("It extends to the whole of India");
  await expect(page.locator("link[rel='canonical']")).toHaveAttribute("href", `https://lexgraph.in${ACT_ROOT}`);
  expect(await page.locator(".provenance-badge").count()).toBeGreaterThan(0);
  expect(html).toMatch(/<a href="\/acts\/indian-contract-act-1872[^"]*"/);
});

test("case law rules: citation, 6-cell grid, 5 drop boxes, verified S.11 only", async ({ page }, testInfo) => {
  test.skip(!isDesktop(testInfo), "desktop coverage");
  const raw = await page.request.get(CASE_PATH);
  expect(raw.status()).toBe(200);
  const rawHtml = await raw.text();
  expect((rawHtml.match(/<details class="rp-dropbox"/g) ?? []).length).toBe(5);
  await page.goto(CASE_PATH);
  await expect(page.getByTestId("case-primary-citation")).toHaveText("(1903) 30 IA 114");
  expect(await page.locator(".case-metadata-grid .case-metadata-cell").count()).toBe(6);
  const dropboxes = page.locator("main details.rp-dropbox");
  expect(await dropboxes.count()).toBe(5);
  const summaries = await dropboxes.locator("summary").allTextContents();
  for (const expected of ["Facts in Summary", "Legal Issues Discussed", "Judgment", "Key Legal Takeaways", "Connected Nodes"]) {
    expect(summaries.some((text) => text.includes(expected)), `missing dropbox ${expected}`).toBe(true);
  }
  expect(await page.locator("main a[href*='section-11']").count()).toBeGreaterThan(0);
  expect(await page.locator("main a[href*='section-2']").count()).toBe(0);
  const html = await page.content();
  expect(html).not.toMatch(/ratio\s+decidendi/i);
  expect(html).not.toMatch(/non-law\s+student/i);
  expect(html).not.toContain("UNREVIEWED");
  await page.getByRole("button", { name: "Expand All" }).click();
  await expect(page.locator("body")).toContainText("A minor is not competent to contract under Section 11");

  // ReadingPanel renders exactly the same 5 approved CASE drop boxes.
  await page.goto("/");
  await waitForHydration(page);
  await page.locator("#graph-node-list button", { hasText: "Mohori" }).click();
  const panel = page.locator("#reading-panel");
  await expect(panel.locator("h2")).toContainText("Mohori");
  expect(await panel.locator("details.rp-dropbox").count()).toBe(5);
});

test("alias and legacy slug URLs return 301 to the single canonical short URL", async ({ request }, testInfo) => {
  test.skip(!isDesktop(testInfo), "desktop coverage");
  const cases: Array<[string, string]> = [
    [`${S2_PATH}/2d`, CL_D_PATH],
    [`${S2_PATH}/2(d)`, CL_D_PATH],
    ["/acts/indian-contract-act-1872/section-2/indian-contract-act-1872-section-2-clause-d", CL_D_PATH],
    ["/acts/indian-contract-act-1872/indian-contract-act-1872-section-2", S2_PATH],
  ];
  for (const [from, to] of cases) {
    const response = await request.get(from, { maxRedirects: 0, failOnStatusCode: false });
    expect(response.status(), `status for ${from}`).toBe(301);
    expect(response.headers()["location"], `location for ${from}`).toBe(to);
  }
});

test("60-node cap banner renders when ego API returns truncated: true", async ({ page }, testInfo) => {
  test.skip(!isDesktop(testInfo), "desktop coverage");
  await page.goto("/");
  await waitForHydration(page);
  await page.route("**/api/graph/ego/**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        center: "IN_CEN_1872_09",
        nodes: [
          {
            node_id: "IN_CEN_1872_09",
            slug: "indian-contract-act-1872",
            node_type: "INSTRUMENT",
            code_label: "ICA, 1872",
            title: "The Indian Contract Act, 1872",
            citation: null,
            status: "IN_FORCE",
            authority_score: 100,
          },
          {
            node_id: "IN_CEN_1872_09:S11",
            slug: "indian-contract-act-1872-section-11",
            node_type: "PROVISION",
            code_label: "S. 11",
            title: "Agreement to do impossible act",
            citation: null,
            status: "IN_FORCE",
            authority_score: 80,
          },
        ],
        edges: [],
        capped_at: 60,
        truncated: true,
      }),
    });
  });
  await page.locator("#graph-node-list button", { hasText: "s. 11" }).dblclick();
  const indicator = page.locator("#graph-paged-indicator");
  await expect(indicator).toBeVisible();
  await expect(indicator).toContainText("60-node cap");
});

test("drop boxes closed by default, Expand All / Collapse All, Copy Bare Act", async ({ page, context }, testInfo) => {
  test.skip(!isDesktop(testInfo), "desktop coverage");
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto(S25_PATH);
  const details = page.locator("main details.rp-dropbox");
  expect(await details.count()).toBeGreaterThanOrEqual(5);
  expect(await details.evaluateAll((els) => els.every((el) => !(el as HTMLDetailsElement).open))).toBe(true);
  const chevron = details.first().locator(".rp-chevron");
  const beforeTransform = await chevron.evaluate((el) => getComputedStyle(el).transform);
  await page.getByRole("button", { name: "Expand All" }).click();
  expect(await details.evaluateAll((els) => els.every((el) => (el as HTMLDetailsElement).open))).toBe(true);
  const afterTransform = await chevron.evaluate((el) => getComputedStyle(el).transform);
  expect(afterTransform).not.toBe(beforeTransform);
  await page.getByRole("button", { name: "Collapse All" }).click();
  expect(await details.evaluateAll((els) => els.every((el) => !(el as HTMLDetailsElement).open))).toBe(true);

  await details.first().locator("summary").click();
  await expect(details.first()).toHaveJSProperty("open", true);
  const copy = page.locator("main [data-rp-action='copy']");
  await copy.click();
  await expect(copy).toHaveText("Copied");

  // Reading panel on landing uses the same collapsed-by-default behaviour.
  await page.goto("/");
  await waitForHydration(page);
  const panel = page.locator("#reading-panel");
  await expect(panel.locator("h2")).toBeVisible();
  const panelDetails = panel.locator("details.rp-dropbox");
  expect(await panelDetails.count()).toBeGreaterThan(0);
  expect(await panelDetails.evaluateAll((els) => els.every((el) => !(el as HTMLDetailsElement).open))).toBe(true);
  await panel.getByRole("button", { name: "Expand All" }).click();
  expect(await panelDetails.evaluateAll((els) => els.every((el) => (el as HTMLDetailsElement).open))).toBe(true);
  await panel.getByRole("button", { name: "Collapse All" }).click();
  expect(await panelDetails.evaluateAll((els) => els.every((el) => !(el as HTMLDetailsElement).open))).toBe(true);
});

test("graph sub-clause bloom, reading panel, breadcrumbs, history sync and ego focus", async ({ page }, testInfo) => {
  test.skip(!isDesktop(testInfo), "desktop coverage");
  const release = await activeRelease(page);
  await page.goto("/");
  await waitForHydration(page);
  const counter = page.getByTestId("graph-counter");
  const panel = page.locator("#reading-panel");

  if (release === "REL_SEED_STATUTES_1") {
    // Phase 5A: selected Section 2 compound provision spawns all ten violet
    // sub-clause children (2(a)-2(j)), respects the 60-node cap, and updates
    // the live counter. Node-list selection then walks sibling navigation.
    const s2Button = page.locator("#graph-node-list [data-node-id='IN_CEN_1872_09:S2']");
    await expect(s2Button).toBeVisible();
    await s2Button.click();
    await expect(page).toHaveURL(new RegExp(`${S2_PATH}$`));
    await expect(panel.locator("h2")).toHaveText("Interpretation-clause");
    const beforeExpand = (await counter.textContent()) ?? "";
    await page.getByRole("button", { name: "Expand Sub-Clauses on Graph" }).click();
    const childButtons = page.locator("#graph-node-list [data-node-type='SUB_CLAUSE']");
    await expect(childButtons).toHaveCount(10);
    for (const letter of "abcdefghij") {
      await expect(page.locator("#graph-node-list button", { hasText: `2(${letter})` })).toBeVisible();
    }
    expect(await childButtons.first().getAttribute("class")).toContain("subclause-node");
    await expect(counter).not.toHaveText(beforeExpand);
    await expect(page.locator("#graph-paged-indicator")).toBeVisible();
    await expect(page.locator("#graph-paged-indicator")).toContainText("60-node cap");

    // 2(a) -> 2(b) -> 2(c) -> 2(d) -> 2(e) via Next sibling navigation.
    const first = page.locator("#graph-node-list button", { hasText: "2(a)" });
    await first.click();
    await expect(page).toHaveURL(/\/acts\/indian-contract-act-1872\/section-2\/clause-a$/);
    await expect(panel.locator("h2")).toHaveText("Proposal — clause (a)");
    await expect(panel.getByTestId("sibling-navigation")).toBeVisible();
    const expectedNext: Array<[string, string]> = [
      ["clause-b", "Acceptance and promise — clause (b)"],
      ["clause-c", "Promisor and promisee — clause (c)"],
      ["clause-d", "Consideration — clause (d)"],
      ["clause-e", "Agreement — clause (e)"],
    ];
    for (const [slug, title] of expectedNext) {
      await panel.getByTestId("next-sibling").click();
      await expect(page).toHaveURL(new RegExp(`/acts/indian-contract-act-1872/section-2/${slug}$`));
      await expect(panel.locator("h2")).toHaveText(title);
    }
    await panel.getByTestId("previous-sibling").click();
    await expect(page).toHaveURL(new RegExp(`${CL_D_PATH}$`));
    await expect(panel.locator("h2")).toHaveText("Consideration — clause (d)");
    return;
  }

  await expect(counter).toHaveText("7 nodes · 7 edges");
  await expect(page.locator("#graph-node-list")).not.toContainText("s. 2(d)");
  await page.getByRole("button", { name: "Expand Sub-Clauses on Graph" }).click();
  await expect(counter).toHaveText("8 nodes · 8 edges");
  await expect(page.locator("#graph-node-list")).toContainText("s. 2(d)");

  const clDButton = page.locator("#graph-node-list button", { hasText: "s. 2(d)" });
  await clDButton.click();
  await expect(page).toHaveURL(new RegExp(`${CL_D_PATH}$`));
  await expect(panel.locator("h2")).toHaveText("Consideration — clause (d)");
  await expect(panel.locator("nav[aria-label='Breadcrumb']")).toContainText("ICA, 1872");
  await expect(panel.locator("nav[aria-label='Breadcrumb']")).toContainText("Section 2");
  await expect(panel.locator("nav[aria-label='Breadcrumb']")).toContainText("2(d)");
  await expect(panel.getByRole("link", { name: /Back/ })).toBeVisible();

  // Browser Back/Forward stay synchronized with URL + Reading Panel.
  await page.goBack();
  await expect(page).toHaveURL(/\/$/);
  await expect(panel.locator("h2")).toContainText("The Indian Contract Act, 1872");
  await page.goForward();
  await expect(page).toHaveURL(new RegExp(`${CL_D_PATH}$`));
  await expect(panel.locator("h2")).toHaveText("Consideration — clause (d)");

  await panel.getByRole("link", { name: /Back/ }).click();
  await expect(page).toHaveURL(new RegExp(`${S2_PATH}$`));
  await expect(panel.locator("h2")).toHaveText("Interpretation-clause");

  // Double-click a node list item enters 1-hop Ego Focus Mode and can exit.
  await page.locator("#graph-node-list button", { hasText: "s. 11" }).dblclick();
  await expect(page.locator("#ego-mode-indicator")).toContainText("Ego Focus Mode");
  await page.getByRole("button", { name: "Exit Ego Focus" }).click();
  await expect(page.locator("#ego-mode-indicator")).toHaveCount(0);
});

test("Phase 5A seed: exact search precision (Section 1 ICA, 19A ICA, 25, 2(d), 250, 25A)", async ({ page }, testInfo) => {
  test.skip(!isDesktop(testInfo), "desktop coverage");
  test.skip((await activeRelease(page)) !== "REL_SEED_STATUTES_1", "requires REL_SEED_STATUTES_1");
  await page.goto("/");
  await waitForHydration(page);
  await page.keyboard.press("Control+K");
  await expect(page.getByTestId("search-dialog")).toBeVisible();
  const input = page.locator("#global-search-input");
  const results = page.locator("#search-results a");

  await input.fill("Section 1 ICA");
  await expect(results).toHaveCount(1);
  await expect(results.first()).toContainText("The Indian Contract Act, 1872");
  await expect(results.first()).toHaveAttribute("href", ACT_ROOT);

  await input.fill("Section 19A ICA");
  await expect(results).toHaveCount(1);
  await expect(results.first()).toContainText("19A");
  await expect(results.first()).toHaveAttribute("href", "/acts/indian-contract-act-1872/section-19a");

  await input.fill("Section 25");
  await expect(page.getByTestId("search-scope")).toContainText("Specify an Act for Section 25");
  await expect(page.getByTestId("search-scope").getByRole("link", { name: "Indian Contract Act, 1872" })).toHaveAttribute("href", ACT_ROOT);

  await input.fill("2(d)");
  await expect(results).toHaveCount(1);
  await expect(results.first()).toContainText("2(d)");
  await expect(results.first()).toHaveAttribute("href", CL_D_PATH);

  await input.fill("250");
  await expect(page.getByTestId("search-empty")).toContainText("No matching nodes");
  await expect(page.locator("#search-results")).toHaveCount(0);

  await input.fill("25A");
  await expect(page.getByTestId("search-empty")).toContainText("No matching nodes");
  await expect(page.locator("#search-results")).toHaveCount(0);
});

test("resizer drag, localStorage persistence, double-click reset and width toggle", async ({ page }, testInfo) => {
  test.skip(!isDesktop(testInfo), "desktop coverage");
  await page.goto("/");
  await waitForHydration(page);
  const panel = page.locator("#reading-panel");
  await expect(panel.locator("h2")).toBeVisible();
  const initialBox = await panel.boundingBox();
  expect(initialBox).not.toBeNull();
  expect(Math.abs(initialBox!.width - 460)).toBeLessThanOrEqual(2);

  const handle = page.locator("#rp-resizer");
  const handleBox = await handle.boundingBox();
  expect(handleBox).not.toBeNull();
  const startX = handleBox!.x + handleBox!.width / 2;
  const startY = handleBox!.y + 120;
  await page.mouse.move(startX, startY);
  await page.mouse.down();
  await expect(page.locator("body")).toHaveClass(/rp-dragging/);
  const userSelect = await page.locator("body").evaluate((el) => getComputedStyle(el).userSelect);
  expect(userSelect).toBe("none");
  await page.mouse.move(startX - 110, startY, { steps: 6 });
  await page.mouse.up();
  const draggedBox = await panel.boundingBox();
  expect(draggedBox!.width).toBeGreaterThan(540);

  const stored = await page.evaluate(() => window.localStorage.getItem("lexgraph:rp-width"));
  expect(Number(stored)).toBeGreaterThan(540);
  await page.reload();
  await expect(page.locator("#reading-panel h2")).toBeVisible();
  const reloadedBox = await page.locator("#reading-panel").boundingBox();
  expect(Math.abs(reloadedBox!.width - Number(stored))).toBeLessThanOrEqual(3);

  await page.locator("#rp-resizer").dblclick();
  const resetBox = await page.locator("#reading-panel").boundingBox();
  expect(Math.abs(resetBox!.width - 460)).toBeLessThanOrEqual(2);
  expect(Number(await page.evaluate(() => window.localStorage.getItem("lexgraph:rp-width")))).toBe(460);

  const toggle = page.locator("#rp-width-toggle");
  await expect(toggle).toHaveText("⇥");
  await toggle.click();
  const expandedBox = await page.locator("#reading-panel").boundingBox();
  expect(Math.abs(expandedBox!.width - Math.round(1440 * 0.65))).toBeLessThanOrEqual(6);
  await expect(toggle).toHaveText("⇔");
  await toggle.click();
  const defaultBox = await page.locator("#reading-panel").boundingBox();
  expect(Math.abs(defaultBox!.width - 460)).toBeLessThanOrEqual(2);
  await expect(toggle).toHaveText("⇥");
});

test("search palette: exact, scope prompt, empty states and Cmd/Ctrl+K", async ({ page }, testInfo) => {
  test.skip(!isDesktop(testInfo), "desktop coverage");
  await page.goto("/");
  await waitForHydration(page);
  await page.keyboard.press("Control+K");
  await expect(page.getByTestId("search-dialog")).toBeVisible();
  const input = page.locator("#global-search-input");

  await input.fill("Section 1 ICA");
  const results = page.locator("#search-results a");
  await expect(results).toHaveCount(1);
  await expect(results.first()).toContainText("The Indian Contract Act, 1872");
  await expect(results.first()).toHaveAttribute("href", ACT_ROOT);

  await input.fill("Section 1");
  await expect(page.getByTestId("search-scope")).toContainText("Specify an Act for Section 1");
  await expect(page.getByTestId("search-scope").getByRole("link", { name: "Indian Contract Act, 1872" })).toHaveAttribute(
    "href",
    ACT_ROOT
  );

  await input.fill("!!!");
  await expect(page.getByTestId("search-empty")).toContainText("No searchable terms survived query sanitization");

  const hindiResponse = page.waitForResponse(
    (res) => res.url().includes("/api/search") && decodeURIComponent(res.url()).includes("अनुबंध")
  );
  await input.fill("अनुबंध");
  await hindiResponse;
  await expect(page.getByTestId("search-empty")).toBeVisible();
  await expect(page.locator("#search-results")).toHaveCount(0);

  await page.keyboard.press("Escape");
  await expect(page.getByTestId("search-dialog")).toHaveCount(0);
});

test("directory modal: Sections and Landmark Cases tabs", async ({ page }, testInfo) => {
  test.skip(!isDesktop(testInfo), "desktop coverage");
  await page.goto("/");
  await waitForHydration(page);
  await page.waitForLoadState("networkidle");
  const directoryButton = page.getByRole("button", { name: "Directory" });
  const modal = page.getByTestId("directory-modal");
  // Retry the click if it lands before the client:load island finishes hydrating.
  await expect
    .poll(
      async () => {
        if (await modal.isVisible().catch(() => false)) return true;
        await directoryButton.click({ timeout: 2000 }).catch(() => {});
        return modal.isVisible().catch(() => false);
      },
      { timeout: 15000 }
    )
    .toBe(true);
  await expect(page.getByTestId("directory-instrument-card")).toContainText("ICA, 1872 · Basic History & Section 1");
  await expect(page.getByTestId("directory-instrument-card")).toHaveAttribute("href", ACT_ROOT);
  await expect(modal).toContainText("Preliminary");
  await expect(modal).toContainText("Chapter II");
  await expect(modal.locator("a[href*='section-25']")).toHaveCount(1);

  await modal.getByRole("tab", { name: "Landmark Cases" }).click();
  await expect(modal.getByRole("tabpanel", { name: "Landmark Cases" })).toContainText(
    "Mohori Bibee v. Dharmodas Ghose"
  );
  await expect(modal.locator(`a[href="${CASE_PATH}"]`)).toHaveCount(1);
  await modal.getByRole("tab", { name: "Sections" }).click();
  await expect(modal.getByTestId("directory-instrument-card")).toBeVisible();
  await modal.getByRole("button", { name: "Close directory" }).click();
  await expect(modal).toHaveCount(0);
});

test("mobile: Graph/Reader switch, reopen active node, keyboard list, focus restoration, overflow", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "mobile-chromium", "mobile only");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await waitForHydration(page);
  await expectNoHorizontalOverflow(page);

  const graphTab = page.locator("#mobile-graph-tab");
  const readerTab = page.locator("#mobile-reader-tab");
  await expect(graphTab).toBeVisible();
  await expect(readerTab).toBeVisible();
  await expect(page.getByTestId("graph-column")).toBeVisible();
  await expect(page.getByTestId("reader-column")).toBeHidden();

  await readerTab.click();
  await expect(page.getByTestId("reader-column")).toBeVisible();
  await expect(page.getByTestId("graph-column")).toBeHidden();
  await expect(page.locator("#reading-panel h2")).toBeVisible();

  await graphTab.click();
  await expect(page.getByTestId("graph-column")).toBeVisible();
  await expect(page.getByTestId("reader-column")).toBeHidden();

  // Persistent control reopens the active node.
  await page.locator("#open-active-node").click();
  await expect(page.getByTestId("reader-column")).toBeVisible();

  // Keyboard accessible node list opens Reader and focus restores to trigger when returning to Graph.
  await graphTab.click();
  const nodeButton = page.locator("[data-testid='node-list-item']", { hasText: "s. 25" });
  const triggerId = await nodeButton.getAttribute("id");
  await nodeButton.focus();
  await expect(nodeButton).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("reader-column")).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`${S25_PATH}$`));
  await expect(page.locator("#reading-panel h2")).toContainText("Agreement without consideration");
  await expectNoHorizontalOverflow(page);

  await graphTab.click();
  await expect(page.getByTestId("graph-column")).toBeVisible();
  await expect
    .poll(async () => page.evaluate(() => document.activeElement?.id ?? ""))
    .toBe(triggerId ?? "");
  await expectNoHorizontalOverflow(page);
});

test("mobile: zero horizontal overflow across SSR pages with enlarged text", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "mobile-chromium", "mobile only");
  await page.setViewportSize({ width: 390, height: 844 });
  for (const route of [ACT_ROOT, S2_PATH, S25_PATH, CL_D_PATH, CASE_PATH]) {
    await page.goto(route);
    await expectNoHorizontalOverflow(page);
    await page.addStyleTag({ content: "html { font-size: 125%; }" });
    await expectNoHorizontalOverflow(page);
  }
});
