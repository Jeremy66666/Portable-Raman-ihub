// Local fixtures only. Invoke the compiled worker directly, with no HTTP server.
import assert from "node:assert/strict";
import { createHash, randomBytes } from "node:crypto";
import worker from "../dist/server/index.js";

const objects = new Map();
let seq = 0;
const BUCKET = {
  async head(key) { return objects.get(key) ?? null },
  async get(key) {
    const obj = objects.get(key);
    if (!obj) return null;
    const response = new Response(obj.data);
    return { ...obj, body: response.body, json: () => response.json(), text: () => response.text() };
  },
  async put(key, data, {onlyIf} = {}) {
    const current = objects.get(key);
    if ((onlyIf?.etagMatches && current?.etag !== onlyIf.etagMatches) ||
        (onlyIf?.etagDoesNotMatch === "*" && current)) return null;
    const obj = {data, etag: String(++seq)};
    objects.set(key, obj);
    return obj;
  },
  async delete(key) { objects.delete(key) },
};
const credentials = () => ({username:"reviewer", password:randomBytes(18).toString("base64url")});
const verifier = ({password}) => createHash("sha256").update(password, "utf8").digest("hex");
const original = credentials();
const env = {
  BUCKET,
  LAB_VIEWER_USERNAME: original.username,
  LAB_SIGNING_KEY: randomBytes(48).toString("base64url"),
  LAB_VIEWER_VERIFIER: verifier(original),
};
const owner = {"oai-authenticated-user-id": "fake-owner", "oai-authenticated-user-email": "owner@example.invalid"};
const other = {"oai-authenticated-user-id": "fake-guest", "oai-authenticated-user-email": "guest@example.invalid"};
const origin = "https://example.invalid";
const data = "/data/catalog.json";
await BUCKET.put("lab/v1" + data, '{"fixture":true}');
async function check(path, status, headers = {}, fields) {
  const req = new Request(origin + path, {
    method: fields ? "POST" : "GET", headers: {Origin:origin, ...headers},
    body: fields ? new URLSearchParams(fields) : undefined,
  });
  const res = await worker.fetch(req, env);
  assert.equal(res.status, status, req.method + " " + path + " returned " + res.status);
  assert.match(res.headers.get("cache-control"), /no-store/);
  return res;
}
async function signIn(fields) {
  const res = await check("/login", 303, {}, fields);
  assert.equal(res.headers.get("location"), "/");
  const cookie = res.headers.get("set-cookie");
  for (const attr of ["Secure", "HttpOnly", "SameSite=Lax", "Path=/", "Max-Age=14400"]) assert.ok(cookie.includes(attr));
  return {Cookie:cookie.split(";")[0]};
}

async function noAdmin(headers) {
  assert.equal((await check("/access", 303, headers)).headers.get("location"), "/");
  await check("/access", 404, headers, {action:"show"});
  await check("/access", 404, headers, {action:"rotate", username:"new-reviewer", confirm:"yes"});
}
for (const headers of [{}, owner, other]) {
  assert.equal((await check("/", 303, headers)).headers.get("location"), "/login");
  const html = await (await check("/login", 200, headers)).text();
  assert.ok(!html.includes(original.password) && !html.includes(env.LAB_VIEWER_VERIFIER));
  await check(data, 401, headers);
  await noAdmin(headers);
}
const crossSite = [{Origin:"https://other.invalid"}, {"Sec-Fetch-Site":"cross-site"}];
for (const headers of crossSite) await check("/login", 403, headers, original);
await check("/login", 401, {}, {...original, password:"incorrect"});
await check("/login", 401, {}, {...original, username:"wrong-user"});
const viewer = await signIn(original);
await check("/", 200, viewer);
assert.ok((await (await check(data, 200, viewer)).json()).fixture);
for (const headers of [{}, owner, other]) {
  await noAdmin({...headers, ...viewer});
  await check(data, 200, {...headers, ...viewer});
}
for (const headers of crossSite) await check("/logout", 403, {...headers, ...viewer}, {});
const now = Date.now;
try {
  Date.now = () => now() + 14401000;
  await check(data, 401, viewer);
} finally { Date.now = now }
await check(data, 200, viewer);
const logout = await check("/logout", 303, viewer, {});
assert.ok(logout.headers.get("set-cookie").includes("Max-Age=0"));
await check(data, 401, viewer);
const prior = await signIn(original);
const replacement = credentials();
env.LAB_VIEWER_VERIFIER = verifier(replacement);
await check(data, 401, prior);
await check("/login", 401, {}, original);
await check(data, 200, await signIn(replacement));
console.log("PASS: viewer-only sign-in, private data, CSRF, expiry, logout, ignored identities and verifier change.");
