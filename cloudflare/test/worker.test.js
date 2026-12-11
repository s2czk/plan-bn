import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import worker from "../src/index.js";

function createEnv() {
  const store = new Map();
  return {
    ALLOWED_ORIGIN: "https://plan.mandaro.eu",
    VAPID_PUBLIC_KEY: "public-vapid-key",
    VAPID_PRIVATE_KEY: "private-vapid-key",
    VAPID_SUBJECT: "mailto:szymon@mandaro.eu",
    DISPATCH_TOKEN: "secret-token",
    PANS_COURSE_URL: "https://www.edukacja.pans-koszalin.pl/course/view.php?id=9443",
    PUBLISHED_SCHEDULE_URL: "https://raw.githubusercontent.com/s2czk/plan-bn/main/schedule.json",
    MONITOR_BASELINE_URL: "https://www.edukacja.pans-koszalin.pl/mod/resource/view.php?id=100",
    MONITOR_BASELINE_LABEL: "plan bn 1 stacjonarne 2026 12 03 plik",
    MONITOR_BASELINE_SHA256: "0".repeat(64),
    PUSH_KV: {
      async put(key, value) { store.set(key, value); },
      async get(key, format) {
        const value = store.get(key);
        if (value === undefined) return null;
        return format === "json" ? JSON.parse(value) : value;
      },
      async delete(key) { store.delete(key); },
      async list({ prefix }) {
        return { keys: [...store.keys()].filter((key) => key.startsWith(prefix)).map((name) => ({ name })), list_complete: true };
      },
      store,
    },
  };
}

test("health and config endpoints return CORS-enabled JSON", async () => {
  const env = createEnv();
  const health = await worker.fetch(new Request("https://worker.test/health", {
    headers: { Origin: "https://plan.mandaro.eu" },
  }), env);
  assert.equal(health.status, 200);
  assert.deepEqual(await health.json(), {
    ok: true,
    service: "plan-bn-push",
    publication_monitor: "*/10 * * * *",
  });
  assert.equal(health.headers.get("access-control-allow-origin"), "https://plan.mandaro.eu");

  const config = await worker.fetch(new Request("https://worker.test/config", {
    headers: { Origin: "https://plan.mandaro.eu" },
  }), env);
  assert.equal(config.status, 200);
  assert.deepEqual(await config.json(), { publicVapidKey: "public-vapid-key" });
});

test("requests from a different website are rejected", async () => {
  const response = await worker.fetch(new Request("https://worker.test/config", {
    headers: { Origin: "https://evil.example" },
  }), createEnv());
  assert.equal(response.status, 403);
});

test("Chrome Android jmt-number Google push hosts are accepted", async () => {
  for (const host of ["jmt17.google.com", "jmt3.google.com"]) {
    const env = createEnv();
    const subscription = {
      endpoint: `https://${host}/fcm/send/test-endpoint`,
      expirationTime: null,
      keys: { p256dh: "p256dh-test", auth: "auth-test" },
    };
    const response = await worker.fetch(new Request("https://worker.test/subscribe", {
      method: "POST",
      headers: { Origin: "https://plan.mandaro.eu", "Content-Type": "application/json" },
      body: JSON.stringify(subscription),
    }), env);
    assert.equal(response.status, 200, host);
    assert.deepEqual(await response.json(), { ok: true });
    assert.equal(env.PUSH_KV.store.size, 1);
  }
});

test("android.googleapis.com push host is accepted", async () => {
  const env = createEnv();
  const subscription = {
    endpoint: "https://android.googleapis.com/gcm/send/test-endpoint",
    keys: { p256dh: "p256dh-test", auth: "auth-test" },
  };
  const response = await worker.fetch(new Request("https://worker.test/subscribe", {
    method: "POST",
    headers: { Origin: "https://plan.mandaro.eu", "Content-Type": "application/json" },
    body: JSON.stringify(subscription),
  }), env);
  assert.equal(response.status, 200);
});

test("a valid device can subscribe and unsubscribe", async () => {
  const env = createEnv();
  const subscription = {
    endpoint: "https://fcm.googleapis.com/fcm/send/test-endpoint",
    expirationTime: null,
    keys: { p256dh: "p256dh-test", auth: "auth-test" },
  };
  const subscribe = await worker.fetch(new Request("https://worker.test/subscribe", {
    method: "POST",
    headers: { Origin: "https://plan.mandaro.eu", "Content-Type": "application/json" },
    body: JSON.stringify(subscription),
  }), env);
  assert.equal(subscribe.status, 200);
  assert.deepEqual(await subscribe.json(), { ok: true });
  assert.equal(env.PUSH_KV.store.size, 1);

  const unsubscribe = await worker.fetch(new Request("https://worker.test/unsubscribe", {
    method: "POST",
    headers: { Origin: "https://plan.mandaro.eu", "Content-Type": "application/json" },
    body: JSON.stringify({ endpoint: subscription.endpoint }),
  }), env);
  assert.equal(unsubscribe.status, 200);
  assert.deepEqual(await unsubscribe.json(), { ok: true });
  assert.equal(env.PUSH_KV.store.size, 0);
});

test("an invalid push endpoint is rejected", async () => {
  const response = await worker.fetch(new Request("https://worker.test/subscribe", {
    method: "POST",
    headers: { Origin: "https://plan.mandaro.eu", "Content-Type": "application/json" },
    body: JSON.stringify({
      endpoint: "https://localhost/private",
      keys: { p256dh: "test", auth: "test" },
    }),
  }), createEnv());
  assert.equal(response.status, 400);
  const data = await response.json();
  assert.equal(data.code, "INVALID_PUSH_SUBSCRIPTION");
  assert.match(data.error, /host usługi Push/);
});

test("endpoint allowlist does not accept lookalike Google hosts", async () => {
  const response = await worker.fetch(new Request("https://worker.test/subscribe", {
    method: "POST",
    headers: { Origin: "https://plan.mandaro.eu", "Content-Type": "application/json" },
    body: JSON.stringify({
      endpoint: "https://jmt17.google.com.evil.example/fcm/send/test",
      keys: { p256dh: "test", auth: "test" },
    }),
  }), createEnv());
  assert.equal(response.status, 400);
});

test("authorized dispatch accepts an empty update", async () => {
  const response = await worker.fetch(new Request("https://worker.test/dispatch", {
    method: "POST",
    headers: {
      Origin: "https://plan.mandaro.eu",
      Authorization: "Bearer secret-token",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ notifications: [] }),
  }), createEnv());
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), {
    notifications: 0, devices: 0, sent: 0, skipped: 0, removed: 0, failed: 0,
  });
});

test("push dispatch requires the private server token", async () => {
  const response = await worker.fetch(new Request("https://worker.test/dispatch", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ notifications: [] }),
  }), createEnv());
  assert.equal(response.status, 401);
});


function sha256(value) {
  return createHash("sha256").update(value).digest("hex");
}

function planPage(resourceId, label) {
  return `<!doctype html><html><body>
    <a href="/mod/resource/view.php?id=101">plan bn 1 mgr stacjonarne 2026 12 05 plik</a>
    <a href="/mod/resource/view.php?id=102">plan bn 1 niestacjonarne 2026 12 06 plik</a>
    <a href="/mod/resource/view.php?id=${resourceId}">${label}</a>
  </body></html>`;
}

test("independent Cloudflare monitor detects a new PDF and retries until Push delivery is possible", async () => {
  const env = createEnv();
  const baselinePdf = "%PDF-1.7\nold baseline";
  const newPdf = "%PDF-1.7\nnew plan";
  env.MONITOR_BASELINE_SHA256 = sha256(baselinePdf);
  const html = planPage("200", "plan bn 1 stacjonarne 2026 12 04 plik");
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (input, init) => {
    const url = typeof input === "string" ? input : input.url;
    if (url.startsWith(env.PANS_COURSE_URL + "&_plan_check=")) {
      assert.equal(new URL(url).searchParams.has("_plan_check"), true);
      assert.equal(init?.headers?.["Cache-Control"], "no-cache, no-store, max-age=0");
      return new Response(html, { status: 200 });
    }
    if (url.startsWith(env.PUBLISHED_SCHEDULE_URL)) {
      return new Response(JSON.stringify({
        source_url: env.MONITOR_BASELINE_URL,
        source_label: env.MONITOR_BASELINE_LABEL,
        source_sha256: env.MONITOR_BASELINE_SHA256,
      }), { status: 200, headers: { "content-type": "application/json" } });
    }
    if (url.startsWith("https://www.edukacja.pans-koszalin.pl/mod/resource/view.php?id=200&_plan_check=")) {
      assert.equal(init?.headers?.["Cache-Control"], "no-cache, no-store, max-age=0");
      return new Response(newPdf, {
        status: 200,
        headers: { "content-type": "application/pdf" },
      });
    }
    throw new Error("Unexpected monitor request: " + url);
  };
  try {
    await worker.scheduled({
      scheduledTime: Date.parse("2026-12-04T16:00:00.000Z"),
      cron: "*/10 * * * *",
    }, env, {});
  } finally {
    globalThis.fetch = originalFetch;
  }

  const status = await env.PUSH_KV.get("monitor:last-check", "json");
  assert.equal(status.ok, true);
  assert.equal(status.result.changed, true);
  assert.equal(status.result.resource.url.endsWith("id=200"), true);
  assert.equal(status.result.resource.date, "2026-12-04");
  assert.equal(status.result.delivery, "pending-no-registered-device");
  assert.equal(await env.PUSH_KV.get("monitor:latest-plan", "json"), null);
});

test("independent Cloudflare monitor does not create alerts for an unchanged PDF", async () => {
  const env = createEnv();
  const currentPdf = "%PDF-1.7\ncurrent plan";
  env.MONITOR_BASELINE_URL = "https://www.edukacja.pans-koszalin.pl/mod/resource/view.php?id=200";
  env.MONITOR_BASELINE_LABEL = "plan bn 1 stacjonarne 2026 12 04 plik";
  env.MONITOR_BASELINE_SHA256 = sha256(currentPdf);
  const html = planPage("200", env.MONITOR_BASELINE_LABEL);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (input, init) => {
    const url = typeof input === "string" ? input : input.url;
    if (url.startsWith(env.PANS_COURSE_URL + "&_plan_check=")) {
      assert.equal(new URL(url).searchParams.has("_plan_check"), true);
      assert.equal(init?.headers?.["Cache-Control"], "no-cache, no-store, max-age=0");
      return new Response(html, { status: 200 });
    }
    if (url.startsWith(env.PUBLISHED_SCHEDULE_URL)) {
      return new Response(JSON.stringify({
        source_url: env.MONITOR_BASELINE_URL,
        source_label: env.MONITOR_BASELINE_LABEL,
        source_sha256: env.MONITOR_BASELINE_SHA256,
      }), { status: 200, headers: { "content-type": "application/json" } });
    }
    if (url.startsWith("https://www.edukacja.pans-koszalin.pl/mod/resource/view.php?id=200&_plan_check=")) {
      assert.equal(init?.headers?.["Cache-Control"], "no-cache, no-store, max-age=0");
      return new Response(currentPdf, {
        status: 200,
        headers: { "content-type": "application/pdf" },
      });
    }
    throw new Error("Unexpected monitor request: " + url);
  };
  try {
    await worker.scheduled({
      scheduledTime: Date.parse("2026-12-04T16:10:00.000Z"),
      cron: "*/10 * * * *",
    }, env, {});
  } finally {
    globalThis.fetch = originalFetch;
  }

  const status = await env.PUSH_KV.get("monitor:last-check", "json");
  assert.equal(status.ok, true);
  assert.equal(status.result.changed, false);
  assert.equal(status.result.delivery, "already-published-by-parser");
});

test("monitor status endpoint exposes the last scheduled check", async () => {
  const env = createEnv();
  await env.PUSH_KV.put("monitor:last-check", JSON.stringify({
    checked_at: "2026-12-04T16:10:00.000Z",
    ok: true,
    result: { changed: false },
  }));
  const response = await worker.fetch(new Request("https://worker.test/monitor/status", {
    headers: { Origin: "https://plan.mandaro.eu" },
  }), env);
  assert.equal(response.status, 200);
  const status = await response.json();
  assert.equal(status.enabled, true);
  assert.equal(status.interval, "10 minutes");
  assert.equal(status.last_check.result.changed, false);
});


test("independent Cloudflare monitor synchronizes silently when GitHub already published the same PDF", async () => {
  const env = createEnv();
  const currentPdf = "%PDF-1.7\\ncurrent published plan";
  const currentSha = sha256(currentPdf);
  const currentUrl = "https://www.edukacja.pans-koszalin.pl/mod/resource/view.php?id=200";
  const currentLabel = "plan bn 1 stacjonarne 2026 12 04 plik";
  const html = planPage("200", currentLabel);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (input, init) => {
    const url = typeof input === "string" ? input : input.url;
    if (url.startsWith(env.PANS_COURSE_URL + "&_plan_check=")) {
      assert.equal(new URL(url).searchParams.has("_plan_check"), true);
      assert.equal(init?.headers?.["Cache-Control"], "no-cache, no-store, max-age=0");
      return new Response(html, { status: 200 });
    }
    if (url.startsWith(env.PUBLISHED_SCHEDULE_URL)) {
      return new Response(JSON.stringify({
        source_url: currentUrl,
        source_label: currentLabel,
        source_sha256: currentSha,
      }), { status: 200, headers: { "content-type": "application/json" } });
    }
    if (url.startsWith("https://www.edukacja.pans-koszalin.pl/mod/resource/view.php?id=200&_plan_check=")) {
      assert.equal(init?.headers?.["Cache-Control"], "no-cache, no-store, max-age=0");
      return new Response(currentPdf, {
        status: 200,
        headers: { "content-type": "application/pdf" },
      });
    }
    throw new Error("Unexpected monitor request: " + url);
  };
  try {
    await worker.scheduled({
      scheduledTime: Date.parse("2026-12-04T16:20:00.000Z"),
      cron: "*/10 * * * *",
    }, env, {});
  } finally {
    globalThis.fetch = originalFetch;
  }

  const status = await env.PUSH_KV.get("monitor:last-check", "json");
  const synchronized = await env.PUSH_KV.get("monitor:latest-plan", "json");
  assert.equal(status.ok, true);
  assert.equal(status.result.changed, false);
  assert.equal(status.result.delivery, "already-published-by-parser");
  assert.equal(synchronized.url, currentUrl);
  assert.equal(synchronized.sha256, currentSha);
});
