// Receipts: lock-screen rest alerts.
//
// The app calls this when the rest clock starts ("schedule"), changes
// (+30 reschedules) or stops ("cancel"). One pending alert per device.
// A cron job calls "dispatch" every few seconds, only when something is
// due, and this sends the web push to the phone.
//
// Deploy with JWT verification OFF: the app calls it without signing in
// (the test copy never signs in). "dispatch" is guarded by the cron secret:
// the cron job reads it from the vault (rest_alert_cron) and sends it, and
// this checks it against the vault through rest_alert_cron_ok(), which only
// the service role can call. One copy, made by the database, never pasted.
//
// Secrets (Edge Functions > Secrets): VAPID_PRIVATE_KEY (the private JWK,
// one line of JSON), VAPID_SUBJECT (mailto:you@example.com).
// SUPABASE_URL and the service key are provided by Supabase.

import { createClient } from "jsr:@supabase/supabase-js@2";
import { buildPushHTTPRequest } from "npm:@pushforge/builder@2.0.4";

const db = createClient(
  Deno.env.get("SUPABASE_URL")!,
  (Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") ?? Deno.env.get("SUPABASE_SECRET_KEY"))!,
  { auth: { persistSession: false } },
);

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, apikey, content-type, x-client-info",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};
const json = (o: unknown, status = 200) =>
  new Response(JSON.stringify(o), { status, headers: { ...CORS, "Content-Type": "application/json" } });
const clip = (v: unknown, n: number) => String(v ?? "").slice(0, n);
const MAX_AHEAD = 15 * 60 * 1000; // a rest longer than 15 minutes is not a rest

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  if (req.method !== "POST") return json({ error: "POST only" }, 405);
  let b: any;
  try { b = await req.json(); } catch { return json({ error: "bad json" }, 400); }

  if (b.action === "dispatch") {
    const given = req.headers.get("x-cron-secret") ?? "";
    const { data: ok, error } = await db.rpc("rest_alert_cron_ok", { s: given });
    if (error || ok !== true) return json({ error: "not allowed" }, 401);
    return json(await dispatch());
  }

  const device = clip(b.device, 64);
  if (!/^[A-Za-z0-9_-]{16,64}$/.test(device)) return json({ error: "bad device" }, 400);

  if (b.action === "cancel") {
    const { error } = await db.from("rest_alerts").delete().eq("device", device);
    return error ? json({ error: error.message }, 500) : json({ ok: true });
  }

  if (b.action === "schedule") {
    const sub = b.sub ?? {};
    const at = Number(b.at);
    const now = Date.now();
    if (typeof sub.endpoint !== "string" || !sub.endpoint.startsWith("https://") || !sub.keys?.p256dh || !sub.keys?.auth) {
      return json({ error: "bad subscription" }, 400);
    }
    if (!(at > now - 5000 && at < now + MAX_AHEAD)) return json({ error: "bad time" }, 400);
    const { error } = await db.from("rest_alerts").upsert({
      device,
      sub: { endpoint: clip(sub.endpoint, 1000), keys: { p256dh: clip(sub.keys.p256dh, 200), auth: clip(sub.keys.auth, 100) } },
      send_at: new Date(at).toISOString(),
      title: clip(b.title, 60) || "Rest is up",
      body: clip(b.body, 120),
    });
    return error ? json({ error: error.message }, 500) : json({ ok: true });
  }

  return json({ error: "unknown action" }, 400);
});

async function dispatch() {
  const cutoff = new Date(Date.now() + 1500).toISOString();
  const { data, error } = await db.from("rest_alerts").select("*").lte("send_at", cutoff).limit(200);
  if (error) return { error: error.message };
  const jwk = JSON.parse(Deno.env.get("VAPID_PRIVATE_KEY") ?? "null");
  const contact = Deno.env.get("VAPID_SUBJECT") ?? "";
  if (!jwk || !contact) return { error: "VAPID_PRIVATE_KEY or VAPID_SUBJECT is not set" };
  let sent = 0, gone = 0, failed = 0;
  const errors: string[] = [];
  await Promise.all((data ?? []).map(async (row) => {
    // Claim the row before sending, so two overlapping runs never send twice.
    // The time filter keeps a newer schedule for the same device untouched.
    const { data: claimed } = await db.from("rest_alerts").delete()
      .eq("device", row.device).lte("send_at", cutoff).select("device");
    if (!claimed?.length) return;
    try {
      const { endpoint, headers, body } = await buildPushHTTPRequest({
        privateJWK: jwk,
        subscription: row.sub,
        message: {
          payload: { title: row.title, body: row.body, tag: "rest" },
          adminContact: contact,
          options: { ttl: 120, urgency: "high", topic: "rest" },
        },
      });
      const r = await fetch(endpoint, { method: "POST", headers, body });
      if (r.ok) sent++;
      else if (r.status === 404 || r.status === 410) gone++; // the phone dropped this subscription
      else { failed++; if (errors.length < 3) errors.push(r.status + " " + (await r.text()).slice(0, 200)); }
    } catch (e) {
      failed++; if (errors.length < 3) errors.push(String(e).slice(0, 200));
    }
  }));
  return { due: data?.length ?? 0, sent, gone, failed, errors };
}
