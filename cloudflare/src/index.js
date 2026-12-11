import { buildPushPayload } from "@block65/webcrypto-web-push";

const JSON_HEADERS = { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" };

function json(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), { status, headers: { ...JSON_HEADERS, ...extraHeaders } });
}

function corsHeaders(request, env) {
  const origin = request.headers.get("Origin");
  const allowed = env.ALLOWED_ORIGIN || "";
  if (origin && origin !== allowed) return null;
  return {
    "access-control-allow-origin": origin || allowed,
    "access-control-allow-methods": "GET, POST, OPTIONS",
    "access-control-allow-headers": "content-type, authorization",
    "access-control-max-age": "86400",
    "vary": "Origin",
  };
}

async function digestHex(value) {
  const bytes = new TextEncoder().encode(value);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((part) => part.toString(16).padStart(2, "0")).join("");
}

async function readJson(request) {
  try {
    return await request.json();
  } catch {
    return null;
  }
}

async function listSubscriptions(kv) {
  const subscriptions = [];
  let cursor;
  do {
    const page = await kv.list({ prefix: "sub:", cursor, limit: 1000 });
    for (const key of page.keys) {
      const value = await kv.get(key.name, "json");
      if (value?.subscription?.endpoint) subscriptions.push({ key: key.name, ...value });
    }
    cursor = page.list_complete ? undefined : page.cursor;
  } while (cursor);
  return subscriptions;
}

function subscriptionValidationError(subscription) {
  if (!subscription || typeof subscription !== "object") {
    return "Brak poprawnych danych subskrypcji Push.";
  }
  if (typeof subscription.endpoint !== "string" || !subscription.endpoint) {
    return "Subskrypcja nie zawiera adresu endpoint.";
  }
  if (
    typeof subscription.keys?.p256dh !== "string" || !subscription.keys.p256dh ||
    typeof subscription.keys?.auth !== "string" || !subscription.keys.auth
  ) {
    return "Subskrypcja nie zawiera wymaganych kluczy p256dh/auth.";
  }
  if (subscription.endpoint.length > 2048) {
    return "Adres endpoint subskrypcji jest zbyt długi.";
  }
  try {
    const endpoint = new URL(subscription.endpoint);
    if (endpoint.protocol !== "https:" || endpoint.username || endpoint.password || endpoint.port) {
      return "Endpoint Push musi być bezpiecznym adresem HTTPS na standardowym porcie.";
    }
    const host = endpoint.hostname.toLowerCase();
    const supportedHost =
      host === "fcm.googleapis.com" ||
      host === "android.googleapis.com" ||
      /^jmt\d+\.google\.com$/.test(host) ||
      host.endsWith(".push.services.mozilla.com") ||
      host === "web.push.apple.com" ||
      host.endsWith(".notify.windows.com");
    if (!supportedHost) {
      return "Nieobsługiwany host usługi Push: " + host;
    }
    return null;
  } catch {
    return "Nieprawidłowy adres endpoint subskrypcji Push.";
  }
}

async function handleSubscribe(request, env) {
  if (!env.PUSH_KV) return json({ error: "Brak konfiguracji KV." }, 503);
  const data = await readJson(request);
  const validationError = subscriptionValidationError(data);
  if (validationError) return json({ error: validationError, code: "INVALID_PUSH_SUBSCRIPTION" }, 400);
  const id = await digestHex(data.endpoint);
  await env.PUSH_KV.put("sub:" + id, JSON.stringify({
    subscription: data,
    createdAt: new Date().toISOString(),
  }));
  return json({ ok: true });
}

async function handleUnsubscribe(request, env) {
  if (!env.PUSH_KV) return json({ error: "Brak konfiguracji KV." }, 503);
  const data = await readJson(request);
  if (typeof data?.endpoint !== "string" || !data.endpoint.startsWith("https://")) {
    return json({ error: "Nieprawidłowy endpoint." }, 400);
  }
  await env.PUSH_KV.delete("sub:" + await digestHex(data.endpoint));
  return json({ ok: true });
}

async function handleDispatch(request, env) {
  if (!env.PUSH_KV || !env.VAPID_PUBLIC_KEY || !env.VAPID_PRIVATE_KEY || !env.VAPID_SUBJECT) {
    return json({ error: "Brak konfiguracji Cloudflare Push." }, 503);
  }
  const expected = env.DISPATCH_TOKEN || "";
  const supplied = (request.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  if (!expected || supplied !== expected) return json({ error: "Nieprawidłowy token." }, 401);

  const data = await readJson(request);
  const notifications = Array.isArray(data?.notifications) ? data.notifications.slice(0, 50) : null;
  if (!notifications) return json({ error: "Oczekiwano tablicy notifications." }, 400);

  const subscriptions = await listSubscriptions(env.PUSH_KV);
  const vapid = {
    subject: env.VAPID_SUBJECT,
    publicKey: env.VAPID_PUBLIC_KEY,
    privateKey: env.VAPID_PRIVATE_KEY,
  };
  const result = { notifications: notifications.length, devices: subscriptions.length, sent: 0, skipped: 0, removed: 0, failed: 0 };

  for (const item of notifications) {
    if (typeof item?.id !== "string" || !item.id) continue;
    const markerSuffix = await digestHex(item.id);
    const bodyText = String(item.push_message || item.message || "W planie zajęć pojawiła się zmiana.");
    const pushData = JSON.stringify({
      title: String(item.title || "Zmiany w planie zajęć").slice(0, 120),
      body: bodyText.slice(0, 240),
      url: String(item.url || "./").slice(0, 500),
      tag: "plan-bn-" + markerSuffix.slice(0, 24),
    });

    for (const entry of subscriptions) {
      const marker = "sent:" + entry.key.slice(4) + ":" + markerSuffix;
      if (await env.PUSH_KV.get(marker)) {
        result.skipped++;
        continue;
      }
      try {
        const payload = await buildPushPayload(
          { data: pushData, options: { ttl: 86400 } },
          entry.subscription,
          vapid
        );
        const response = await fetch(entry.subscription.endpoint, payload);
        if (response.status === 404 || response.status === 410) {
          await env.PUSH_KV.delete(entry.key);
          result.removed++;
          continue;
        }
        if (!response.ok) {
          result.failed++;
          continue;
        }
        await env.PUSH_KV.put(marker, "1", { expirationTtl: 604800 });
        result.sent++;
      } catch (error) {
        result.failed++;
        console.error("Push delivery failed:", error?.message || String(error));
      }
    }
  }

  return json(result, result.failed ? 502 : 200);
}


const DEFAULT_PANS_COURSE_URL = "https://www.edukacja.pans-koszalin.pl/course/view.php?id=9443";
const MONITOR_STATE_KEY = "monitor:latest-plan";
const MONITOR_STATUS_KEY = "monitor:last-check";

function htmlText(value) {
  return String(value || "")
    .replace(/<[^>]*>/g, " ")
    .replace(/&nbsp;|&#160;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/\s+/g, " ")
    .trim();
}

function findLatestBnResource(html, courseUrl) {
  const anchors = String(html || "").matchAll(/<a\b([^>]*)>([\s\S]*?)<\/a>/gi);
  const candidates = [];
  for (const match of anchors) {
    const hrefMatch = /\bhref\s*=\s*(["'])(.*?)\1/i.exec(match[1]);
    if (!hrefMatch || !hrefMatch[2].includes("mod/resource/view.php")) continue;
    const label = htmlText(match[2]).toLocaleLowerCase("pl");
    const titleMatch = /\btitle\s*=\s*(["'])(.*?)\1/i.exec(match[1]);
    const title = htmlText(titleMatch?.[2] || "").toLocaleLowerCase("pl");
    const searchable = (label + " " + title).trim();
    const tokens = new Set(searchable.split(/[^a-z0-9]+/).filter(Boolean));
    if (!["bn", "1", "stacjonarne"].every((token) => tokens.has(token))) continue;
    if (tokens.has("mgr") || tokens.has("niestacjonarne")) continue;

    const url = new URL(hrefMatch[2].replace(/&amp;/gi, "&"), courseUrl);
    const courseOrigin = new URL(courseUrl).origin;
    if (url.protocol !== "https:" || url.origin !== courseOrigin) {
      throw new Error("Zasób planu BN wskazuje na nieoczekiwany adres spoza domeny kursu PANS.");
    }

    const dateMatch = /\b(20\d{2})[\s._/-]+([01]?\d)[\s._/-]+([0-3]?\d)\b/.exec(searchable);
    let date = null;
    if (dateMatch) {
      const year = Number(dateMatch[1]);
      const month = Number(dateMatch[2]);
      const day = Number(dateMatch[3]);
      const parsed = new Date(Date.UTC(year, month - 1, day));
      if (
        parsed.getUTCFullYear() === year &&
        parsed.getUTCMonth() === month - 1 &&
        parsed.getUTCDate() === day
      ) {
        date = parsed.toISOString().slice(0, 10);
      }
    }
    candidates.push({ label: label || title, url: url.href, date });
  }

  if (!candidates.length) {
    throw new Error("Na stronie kursu PANS nie znaleziono planu BN I stacjonarne.");
  }
  const dated = candidates.filter((item) => item.date);
  const undated = candidates.filter((item) => !item.date);
  if (dated.length && undated.length) {
    throw new Error("Wśród planów BN I stacjonarne są dokumenty datowane i niedatowane; wybór jest niejednoznaczny.");
  }
  if (!dated.length) {
    if (candidates.length !== 1) {
      throw new Error("Znaleziono kilka niedatowanych planów BN I stacjonarne.");
    }
    return candidates[0];
  }
  const newestDate = dated.reduce((latest, item) => item.date > latest ? item.date : latest, "");
  const newest = dated.filter((item) => item.date === newestDate);
  if (newest.length !== 1) {
    throw new Error("Najnowszy plan BN I stacjonarne jest niejednoznaczny.");
  }
  return newest[0];
}

async function digestBytesHex(bytes) {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((part) => part.toString(16).padStart(2, "0")).join("");
}

function monitorBaseline(env) {
  const baseline = {
    url: env.MONITOR_BASELINE_URL || "",
    label: env.MONITOR_BASELINE_LABEL || "",
    sha256: env.MONITOR_BASELINE_SHA256 || "",
  };
  if (!baseline.url || !baseline.label || !/^[a-f0-9]{64}$/i.test(baseline.sha256)) {
    throw new Error("Brak prawidłowej wersji bazowej monitorowania planu PANS.");
  }
  return baseline;
}

function samePublishedSource(left, right) {
  return !!left && !!right &&
    left.url === right.url &&
    left.label === right.label &&
    left.sha256 === right.sha256;
}

async function readPublishedScheduleSource(env, fetcher, headers) {
  const scheduleUrl = env.PUBLISHED_SCHEDULE_URL || "";
  if (!scheduleUrl) throw new Error("Brak adresu aktualnie opublikowanego schedule.json.");
  const url = new URL(scheduleUrl);
  url.searchParams.set("monitor_check", String(Date.now()));
  const response = await fetcher(url.href, { headers, redirect: "follow" });
  if (!response.ok) {
    throw new Error("Nie udało się odczytać opublikowanego schedule.json: HTTP " + response.status + ".");
  }
  const payload = await response.json();
  const source = {
    url: String(payload?.source_url || ""),
    label: String(payload?.source_label || ""),
    sha256: String(payload?.source_sha256 || ""),
  };
  if (!source.url || !source.label || !/^[a-f0-9]{64}$/i.test(source.sha256)) {
    throw new Error("Opublikowany schedule.json nie zawiera prawidłowej tożsamości źródłowego PDF.");
  }
  return source;
}

async function monitorLatestPublishedPlan(env, fetcher = fetch) {
  if (!env.PUSH_KV) throw new Error("Brak przestrzeni KV dla monitora PANS.");
  const baseline = monitorBaseline(env);
  const courseUrl = env.PANS_COURSE_URL || DEFAULT_PANS_COURSE_URL;
  const headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Cache-Control": "no-cache, no-store, max-age=0",
    "Pragma": "no-cache",
  };
  const pageRequestUrl = new URL(courseUrl);
  pageRequestUrl.searchParams.set("_plan_check", String(Date.now()));

  const pageResponse = await fetcher(pageRequestUrl.href, { headers, redirect: "follow" });
  if (!pageResponse.ok) throw new Error("Strona kursu PANS zwróciła HTTP " + pageResponse.status + ".");
  const resource = findLatestBnResource(await pageResponse.text(), courseUrl);

  const pdfRequestUrl = new URL(resource.url);
  pdfRequestUrl.searchParams.set("_plan_check", String(Date.now()));
  const pdfResponse = await fetcher(pdfRequestUrl.href, {
    headers: { ...headers, Referer: courseUrl },
    redirect: "follow",
  });
  if (!pdfResponse.ok) throw new Error("Dokument planu PANS zwrócił HTTP " + pdfResponse.status + ".");
  const pdfBytes = new Uint8Array(await pdfResponse.arrayBuffer());
  const pdfHeader = new TextDecoder().decode(pdfBytes.slice(0, 1024));
  if (!pdfHeader.includes("%PDF-")) {
    throw new Error("Wybrany zasób PANS nie jest prawidłowym plikiem PDF.");
  }

  const current = {
    url: resource.url,
    label: resource.label,
    date: resource.date,
    sha256: await digestBytesHex(pdfBytes),
  };
  const published = await readPublishedScheduleSource(env, fetcher, headers);
  const previous = await env.PUSH_KV.get(MONITOR_STATE_KEY, "json");

  // If GitHub has already parsed and published this exact PDF, synchronize silently.
  // This prevents a second generic Push after the normal detailed notification.
  if (samePublishedSource(current, published)) {
    if (!samePublishedSource(current, previous)) {
      await env.PUSH_KV.put(MONITOR_STATE_KEY, JSON.stringify(current));
    }
    return {
      changed: false,
      resource: current,
      delivery: "already-published-by-parser",
    };
  }

  const comparison = previous || published || baseline;
  const changed = !samePublishedSource(current, comparison);
  if (!changed) {
    return { changed: false, resource: current, delivery: "not-needed" };
  }

  const notificationId = "moodle-publication-" +
    await digestHex(current.url + "|" + current.label + "|" + current.sha256);
  const notification = {
    id: notificationId,
    title: "Nowy plan PANS opublikowany",
    push_message: "PANS opublikowała nową wersję planu BN I stacjonarne: " +
      current.label + ". Otwórz aktualny plan i sprawdź zmiany.",
    url: current.date ? "./?date=" + current.date : "./",
  };
  const dispatchRequest = new Request("https://worker.internal/dispatch", {
    method: "POST",
    headers: {
      "Authorization": "Bearer " + (env.DISPATCH_TOKEN || ""),
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ notifications: [notification] }),
  });
  const dispatchResponse = await handleDispatch(dispatchRequest, env);
  const delivery = await dispatchResponse.json();
  if (!dispatchResponse.ok || delivery.failed > 0) {
    throw new Error("Nie udało się dostarczyć alertu o nowej publikacji planu: " + JSON.stringify(delivery));
  }

  const confirmed = delivery.sent + delivery.skipped > 0;
  if (confirmed) {
    await env.PUSH_KV.put(MONITOR_STATE_KEY, JSON.stringify(current));
  }
  return {
    changed: true,
    resource: current,
    delivery: confirmed ? "confirmed" : "pending-no-registered-device",
    push: delivery,
  };
}

async function monitorStatus(env) {
  const baseline = monitorBaseline(env);
  const lastCheck = env.PUSH_KV
    ? await env.PUSH_KV.get(MONITOR_STATUS_KEY, "json")
    : null;
  const lastConfirmed = env.PUSH_KV
    ? await env.PUSH_KV.get(MONITOR_STATE_KEY, "json")
    : null;
  return {
    enabled: true,
    interval: "10 minutes",
    baseline,
    last_confirmed_publication: lastConfirmed || baseline,
    last_check: lastCheck,
  };
}

async function runPublicationMonitor(env, scheduledTime, cron) {
  const checkedAt = new Date().toISOString();
  try {
    const result = await monitorLatestPublishedPlan(env);
    const record = {
      checked_at: checkedAt,
      scheduled_time: scheduledTime ? new Date(scheduledTime).toISOString() : checkedAt,
      cron: cron || "*/10 * * * *",
      ok: true,
      result,
    };
    await env.PUSH_KV.put(MONITOR_STATUS_KEY, JSON.stringify(record));
    console.log("PANS publication monitor:", JSON.stringify(record));
    return record;
  } catch (error) {
    const record = {
      checked_at: checkedAt,
      scheduled_time: scheduledTime ? new Date(scheduledTime).toISOString() : checkedAt,
      cron: cron || "*/10 * * * *",
      ok: false,
      error: error?.message || String(error),
    };
    try {
      await env.PUSH_KV.put(MONITOR_STATUS_KEY, JSON.stringify(record));
    } catch (statusError) {
      console.error("Could not save monitor status:", statusError?.message || String(statusError));
    }
    console.error("PANS publication monitor failed:", record.error);
    throw error;
  }
}

export default {
  async fetch(request, env) {
    const cors = corsHeaders(request, env);
    if (!cors) return json({ error: "Niedozwolone źródło." }, 403);
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
    const url = new URL(request.url);
    const route = url.pathname.replace(/\/+$/, "") || "/";

    if (request.method === "GET" && route === "/health") {
      return json({ ok: true, service: "plan-bn-push", publication_monitor: "*/10 * * * *" }, 200, cors);
    }
    if (request.method === "GET" && route === "/monitor/status") {
      try {
        return json(await monitorStatus(env), 200, cors);
      } catch (error) {
        return json({ error: error?.message || String(error) }, 503, cors);
      }
    }
    if (request.method === "GET" && route === "/config") {
      return json({ publicVapidKey: env.VAPID_PUBLIC_KEY || "" }, 200, cors);
    }
    if (request.method === "POST" && route === "/subscribe") {
      return handleSubscribe(request, env).then((response) => addCors(response, cors));
    }
    if (request.method === "POST" && route === "/unsubscribe") {
      return handleUnsubscribe(request, env).then((response) => addCors(response, cors));
    }
    if (request.method === "POST" && route === "/dispatch") {
      return handleDispatch(request, env).then((response) => addCors(response, cors));
    }
    return json({ error: "Nie znaleziono endpointu." }, 404, cors);
  },

  async scheduled(controller, env) {
    await runPublicationMonitor(env, controller?.scheduledTime, controller?.cron);
  },
};

function addCors(response, cors) {
  const headers = new Headers(response.headers);
  for (const [key, value] of Object.entries(cors)) headers.set(key, value);
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}
