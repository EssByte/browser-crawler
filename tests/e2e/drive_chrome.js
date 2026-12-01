// Browse URLs in one Chrome profile, then close Chrome so History is flushed.
// usage: node drive_chrome.js [--hold <readyFile> <stopFile>] <userDataDir> <profileDir> <url>...
//   --hold: after browsing, create <readyFile> and keep Chrome OPEN until
//           <stopFile> exists (used to test reading history while Chrome runs).
const fs = require('fs');
const { chromium } = require('playwright');

(async () => {
  let args = process.argv.slice(2);
  let hold = null;
  if (args[0] === '--hold') {
    hold = { ready: args[1], stop: args[2] };
    args = args.slice(3);
  }
  const [userDataDir, profileDir, ...urls] = args;
  const context = await chromium.launchPersistentContext(userDataDir, {
    channel: 'chromium', // full Chromium in new-headless mode; the headless shell keeps no History
    headless: true,
    args: [`--profile-directory=${profileDir}`],
  });
  const page = context.pages()[0] || (await context.newPage());
  for (const url of urls) {
    await page.goto(url, { waitUntil: 'load' });
  }
  if (hold) {
    fs.writeFileSync(hold.ready, 'ready');
    while (!fs.existsSync(hold.stop)) {
      await new Promise((r) => setTimeout(r, 200));
    }
  }
  await context.close();
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
