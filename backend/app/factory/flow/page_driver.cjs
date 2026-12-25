// Opens one address in a real browser, once at each size it is given, and prints what
// the page then is, as one JSON line. Run by live_page.py:
//   node page_driver.cjs <address> '[{"name": "phone", "width": 390, "height": 844}, ...]'
const { chromium } = require('@playwright/test');

async function main() {
  const [address, sizes] = [process.argv[2], JSON.parse(process.argv[3])];
  const browser = await chromium.launch();
  const seen = [];
  try {
    for (const { name, width, height } of sizes) {
      const page = await browser.newPage({ viewport: { width, height } });
      const reply = await page.goto(address, { waitUntil: 'load', timeout: 20000 });
      const measured = await page.evaluate(() => ({
        width: window.innerWidth,
        height: window.innerHeight,
        page_height: document.documentElement.scrollHeight,
        sideways: document.documentElement.scrollWidth > window.innerWidth,
        text: document.body.innerText.slice(0, 2000),
      }));
      const picture = await page.screenshot();
      seen.push({ name, status: reply ? reply.status() : null, ...measured, picture_bytes: picture.length });
      await page.close();
    }
  } finally {
    await browser.close();
  }
  process.stdout.write(JSON.stringify(seen) + '\n');
}

main().catch((error) => {
  process.stderr.write(String(error && error.message ? error.message : error) + '\n');
  process.exit(1);
});
