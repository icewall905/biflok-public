import { strict as assert } from "node:assert";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";

const source = file => readFileSync(new URL(file, import.meta.url), "utf8");

describe("Mail window (Pop out and the Biflok Mail app)", () => {
  it("has its own installable manifest scoped to /mail-app/", () => {
    const manifest = JSON.parse(source("../public/mail-app.webmanifest"));
    assert.equal(manifest.id, "/mail-app/");
    assert.equal(manifest.scope, "/mail-app/");
    assert.equal(manifest.start_url, "/mail-app/#/mail");
    assert.equal(manifest.name, "Biflok Mail");
    assert.equal(manifest.display, "standalone");
    assert.ok(manifest.icons.some(icon => icon.sizes === "512x512"));
    assert.ok(manifest.icons.some(icon => icon.purpose === "maskable"));
  });

  it("the Mailbox offers Pop out in the console and Install in the Mail window", () => {
    const mailbox = source("../src/pages/mail-triage/mailbox.tsx");
    assert.match(mailbox, /actions=\{<MailWindowActions \/>\}/);
    assert.match(mailbox, /popOutMail\("\/mail"\)/);
    assert.match(mailbox, /Pop out/);
    assert.match(mailbox, /installMailApp\(\)/);
  });

  it("the Mail window shows only Mail routes, without the sidebar", () => {
    const main = source("../src/main.tsx");
    assert.match(main, /if \(mailWindow\) return <MailWindow /);
    assert.match(main, /<div className="shell mail-window">/);
    assert.match(main, /isMailRoute\(current\.path\) && <RoutedPage/);
    assert.match(main, /navigate\("\/mail", \{ replace: true \}\)/);
    assert.match(main, /watchInstallPrompt\(\);/);
    // An empty address lands on the default page: that just shows the Mailbox, no console tab.
    assert.match(main, /const landing = \[defaultPath, basicDefaultPath, "\/today"\]\.includes\(current\.path\);/);
  });

  it("the helpers address the Mail window and keep other routes in the console", () => {
    const helper = source("../src/lib/mail-window.ts");
    assert.match(helper, /export const MAIL_APP_PATH = "\/mail-app\/";/);
    assert.match(helper, /return `\$\{MAIL_APP_PATH\}#\$\{isMailRoute\(path\) \? path : "\/mail"\}`;/);
    assert.match(helper, /window\.open\(mailWindowUrl\(path\), MAIL_WINDOW_NAME, `popup=yes/);
  });

  it("the service worker caches the Mail window page apart from the console page", () => {
    const worker = source("../public/sw.js");
    assert.match(worker, /startsWith\("\/mail-app"\) \? "\/mail-app\/" : "\/"/);
    assert.match(worker, /cache\.addAll\(\["\/", "\/mail-app\/"\]\)/);
  });
});
