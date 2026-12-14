import {
  tracked,
  business,
  safePath,
  displayPath,
  evidence,
  cleanShape,
  learnRules,
  pageKey,
} from "./features.js";

const dnr = chrome.declarativeNetRequest;
const host = (msg) =>
  chrome.runtime.sendNativeMessage("local.tracequiet.host", msg);
const session = chrome.storage.session,
  local = chrome.storage.local;
const web = /^https?:\/\//;
const diagnostic = new Set(
  "widget status init bootstrap state config panel load list details profile health update settings ready api sync".split(
    " ",
  ),
);
const types = ["ping", "image", "xmlhttprequest", "other"];
const observing = { urls: ["http://*/*", "https://*/*"], types };
const states = new Map();
const allowedDecisions = new Map();
let cacheEpoch;
function skipSample(site, item) {
  const key = JSON.stringify([
    site,
    item.origin,
    item.path,
    item.method,
    item.type,
  ]);
  const until = allowedDecisions.get(key);
  if (until && until > now()) return true;
  if (until) allowedDecisions.delete(key);
  return false;
}
const inFlight = new Map(),
  samples = new Map(),
  events = new Map(),
  pages = new Map();
let flushTimer,
  reviewRunning = false,
  flushTask = null,
  service = "等待连接",
  cloud = false,
  learningIssue = "",
  retryAt = 0;
let alarmUpdate = Promise.resolve();
function scheduleRetry(when) {
  const next = alarmUpdate.then(async () => {
    const existing = await chrome.alarms.get("retry");
    if (!existing || existing.scheduledTime > when)
      await chrome.alarms.create("retry", { when });
  });
  alarmUpdate = next.catch(() => {});
  return next;
}
function status() {
  return { service, cloud, learningIssue, retryAt };
}
function publishStatus() {
  // Only an open popup listens. No polling or background port is needed.
  void chrome.runtime.sendMessage({ op: "learningStatus", ...status() }).catch(() => {});
}
let serial = Promise.resolve();
function mutate(fn) {
  const result = serial.then(fn);
  serial = result.catch(() => {});
  return result;
}
const now = () => Math.floor(Date.now() / 1000);
function newId() {
  return (
    100000000 + (crypto.getRandomValues(new Uint32Array(1))[0] % 1900000000)
  );
}
async function getTabPage(id) {
  if (pages.has(id)) return pages.get(id);
  const tab = await chrome.tabs.get(id);
  if (!web.test(tab.url)) return null;
  return new URL(tab.url);
}
function deferredFlush() {
  if (!flushTimer)
    flushTimer = setTimeout(() => {
      flushTimer = null;
      void flush();
    }, 2200);
}
function addEvent(row) {
  const k = JSON.stringify([
    row.site,
    row.path,
    row.target,
    row.method,
    row.rule,
    row.kind,
  ]);
  const prev = events.get(k);
  if (prev) {
    prev.count++;
    prev.stamp = row.stamp;
  } else if (events.size < 480) events.set(k, { ...row, count: 1 });
  deferredFlush();
}
// Responses lack a webRequest requestId in the page. Join only to real requests from
// the same browser document, method and exact endpoint. All matching variants share a rule.
const observations = new Map();
const observationKey = (tab, doc, method, url) =>
  JSON.stringify([tab, doc, method, url]);
function mergeShape(row, detail) {
  if (detail.large) {
    row.large = true;
    return;
  }
  if (row.large) return;
  const encoded = JSON.stringify(cleanShape(detail.shape));
  if (
    row.shapes.length < 2 &&
    !row.shapes.some((s) => JSON.stringify(s) === encoded)
  )
    row.shapes.push(JSON.parse(encoded));
  if (!row.meta.includes("response_upto_4k")) row.meta.push("response_upto_4k");
}
chrome.runtime.onMessage.addListener((m, sender) => {
  if (
    !["responseShape", "decodedLarge"].includes(m?.op) ||
    sender.id !== chrome.runtime.id ||
    !sender.tab ||
    !sender.documentId
  )
    return;
  if (m.op === "decodedLarge") {
    const matches = ["GET", "POST", "PUT", "PATCH"]
      .map((method) =>
        observations.get(
          observationKey(sender.tab.id, sender.documentId, method, m.url),
        ),
      )
      .filter((slot) => slot && Date.now() < slot.expires);
    if (matches.length === 1) matches[0].row.large = true;
    return;
  }
  const slot = observations.get(
    observationKey(sender.tab.id, sender.documentId, m.method, m.url),
  );
  if (slot && Date.now() < slot.expires) mergeShape(slot.row, m);
});
chrome.webRequest.onBeforeRequest.addListener(
  (d) => {
    if (
      d.tabId < 0 ||
      !["GET", "POST", "PUT", "PATCH"].includes(d.method) ||
      inFlight.size >= 2500
    )
      return;
    const u = new URL(d.url),
      path = safePath(u.pathname);
    if (!path) return;
    const item = {
      page: getTabPage(d.tabId).catch(() => null),
      query: !!u.search,
      origin: u.origin,
      path,
      method: d.method,
      type: d.type,
    };
    const page = pages.get(d.tabId);
    item.cached = page && skipSample(page.hostname, item);
    inFlight.set(d.requestId, item);
    if (item.cached) return;
    Object.assign(item, evidence(u, d.requestBody, d.method), { shapes: [] });
    if (d.type === "xmlhttprequest" && d.documentId) {
      const key = observationKey(
        d.tabId,
        d.documentId,
        d.method,
        u.origin + path,
      );
      observations.delete(key);
      if (observations.size >= 240)
        observations.delete(observations.keys().next().value);
      observations.set(key, { row: item, expires: Date.now() + 30000 });
    }
  },
  observing,
  ["requestBody"],
);
chrome.webRequest.onErrorOccurred.addListener(
  (d) => inFlight.delete(d.requestId),
  observing,
);
chrome.webRequest.onBeforeRedirect.addListener(
  (d) => inFlight.delete(d.requestId),
  observing,
);
chrome.webRequest.onCompleted.addListener(
  async (d) => {
    const item = inFlight.get(d.requestId);
    inFlight.delete(d.requestId);
    if (!item || d.statusCode < 200 || d.statusCode >= 300 || d.fromCache)
      return;
    const page = await item.page;
    delete item.page;
    if (!page) return;
    item.site = page.hostname;
    if (item.cached || skipSample(item.site, item)) {
      void markTrialDelivery(d.tabId, item);
      return;
    }
    const length = d.responseHeaders?.find(
      (h) => h.name.toLowerCase() === "content-length",
    )?.value;
    const size =
      length !== undefined && /^\d+$/.test(length) ? Number(length) : null;
    const empty = d.statusCode === 204 || size === 0;
    const small = empty || (size !== null && size <= 128);
    const mime =
      d.responseHeaders?.find((h) => h.name.toLowerCase() === "content-type")
        ?.value || "";
    item.meta.push(
      empty
        ? "response_empty"
        : /json/i.test(mime)
          ? "response_json"
          : /^image\//i.test(mime)
            ? "response_image"
            : /^text\//i.test(mime)
              ? "response_text"
              : "response_other",
    );
    if (empty || (size !== null && size <= 4096))
      item.meta.push("response_upto_4k");
    else if (size === null) item.meta.push("response_size_unknown");
    item.large ||= size !== null && size > 4096;
    // Skip ordinary full-size images before writing a sample or waking the model.
    if (item.type === "image" && !small) return;
    const k = JSON.stringify([
      item.site,
      item.origin,
      item.path,
      item.method,
      item.type,
    ]);
    let row = samples.get(k);
    if (row) {
      row.count++;
      row.small += Number(small);
      row.keys = [...new Set([...row.keys, ...item.keys])].slice(0, 48);
      row.meta = [...new Set([...row.meta, ...item.meta])];
      for (const shape of item.shapes) mergeShape(row, { shape });
      row.large ||= item.large;
    } else if (samples.size < 240) {
      row = { ...item, count: 1, small: Number(small) };
      samples.set(k, row);
    }
    if (row?.large) {
      row.keys = [];
      row.shapes = [];
    }
    if (row && d.documentId && d.type === "xmlhttprequest") {
      const slot = observations.get(
        observationKey(
          d.tabId,
          d.documentId,
          d.method,
          item.origin + item.path,
        ),
      );
      if (slot?.row === item) {
        slot.row = row;
        slot.expires = Date.now() + 2200;
      }
    }
    deferredFlush();
    void markTrialDelivery(d.tabId, item);
  },
  observing,
  ["responseHeaders"],
);

async function syncRules(version) {
  if (!version) return;
  const known = (await local.get("rulesVersion")).rulesVersion;
  if (known?.epoch === version.epoch && known.seq >= version.seq) return;
  const rows = [];
  let after = 0;
  while (true) {
    const part = await host({ op: "rulesPage", after });
    if (part.error) throw Error(part.error);
    if (
      part.version.epoch !== version.epoch ||
      part.version.seq !== version.seq
    ) {
      await scheduleRetry(Date.now() + 30000);
      return;
    }
    rows.push(...part.rows);
    if (part.rows.length < 240) break;
    after = part.rows.at(-1).id;
  }
  const existing = (await dnr.getDynamicRules()).filter(
    (r) => r.id >= 10000 && r.id < 100000000,
  );
  const byId = new Map(existing.map((r) => [r.id, r])),
    wanted = rows.flatMap(learnRules);
  function same(rule) {
    const cond = byId.get(rule.id)?.condition,
      target = rule.condition;
    return (
      cond?.urlFilter === target.urlFilter &&
      cond?.topDomains?.[0] === target.topDomains[0] &&
      cond?.requestMethods?.[0] === target.requestMethods[0] &&
      cond?.resourceTypes?.[0] === target.resourceTypes[0]
    );
  }
  const keep = new Set(wanted.map((r) => r.id));
  const removeRuleIds = existing
    .filter((r) => !keep.has(r.id))
    .map((r) => r.id);
  const addRules = wanted.filter((r) => !same(r));
  removeRuleIds.push(
    ...addRules.filter((r) => byId.has(r.id)).map((r) => r.id),
  );
  if (removeRuleIds.length || addRules.length)
    await dnr.updateDynamicRules({ removeRuleIds, addRules });
  await local.set({ rulesVersion: version });
}
async function accept(response) {
  if (response.error) throw Error(response.error);
  await mutate(() => syncRules(response.version));
  if (response.version?.epoch && response.version.epoch !== cacheEpoch) {
    allowedDecisions.clear();
    cacheEpoch = response.version.epoch;
  }
  for (const hint of response.cache ?? []) {
    const key = JSON.stringify(hint.slice(0, 5));
    if (allowedDecisions.size >= 6000 && !allowedDecisions.has(key))
      allowedDecisions.delete(allowedDecisions.keys().next().value);
    allowedDecisions.set(key, hint[5]);
  }
  const changed = service !== "本地服务已连接" ||
    ("cloud" in response && (cloud !== response.cloud ||
      learningIssue !== response.learningIssue || retryAt !== response.retryAt));
  service = "本地服务已连接";
  if ("cloud" in response) cloud = response.cloud;
  if ("learningIssue" in response) learningIssue = response.learningIssue;
  if ("retryAt" in response) retryAt = response.retryAt;
  if (response.retryAt) await scheduleRetry(response.retryAt * 1000);
  if (changed) publishStatus();
}
async function retryLocal() {
  service = "本地服务未就绪";
  publishStatus();
  await scheduleRetry(Date.now() + 120000);
}
async function review() {
  if (reviewRunning) return;
  reviewRunning = true;
  try {
    const r = await host({ op: "review" });
    await accept(r);
    if (r.pending || r.busy) await scheduleRetry(Date.now() + 30000);
  } catch {
    await retryLocal();
  } finally {
    reviewRunning = false;
  }
}
function flush(force = false) {
  if (!flushTask)
    flushTask = flushOnce(force).finally(() => {
      flushTask = null;
      if (service !== "本地服务未就绪" && (samples.size || events.size))
        deferredFlush();
    });
  return flushTask;
}
// Keep framed native messages below the host's 1 MiB input limit even for dense JSON schemas.
function takeBatch(map, limit) {
  const rows = [];
  for (const [key, row] of map) {
    map.delete(key);
    rows.push(row);
    if (rows.length === limit) break;
  }
  return rows;
}
async function flushOnce(force) {
  try {
    // A persisted outbox makes a lost native response safe to retry with its original batch id.
    let { outbox } = await local.get("outbox");
    if (outbox) {
      const r = await host(outbox);
      await accept(r);
      await local.remove("outbox");
      if (r.pending) void review();
    }
    const batch = {
      op: "ingest",
      batch: crypto.randomUUID(),
      samples: takeBatch(samples, 80),
      events: takeBatch(events, 120),
    };
    if (batch.samples.length || batch.events.length) {
      await local.set({ outbox: batch });
      const r = await host(batch);
      await accept(r);
      await local.remove("outbox");
      if (r.pending) void review();
    } else if (force) {
      const r = await host({ op: "sync" });
      await accept(r);
      if (r.pending) void review();
    }
  } catch {
    await retryLocal();
  }
}
const readyRules = fetch(chrome.runtime.getURL("known.json")).then((r) =>
  r.json(),
);
async function blockRules() {
  return [...(await readyRules), ...(await dnr.getDynamicRules())].filter(
    (r) => r.action.type === "block",
  );
}
async function pageState(id) {
  if (!states.has(id)) {
    const stored = (await session.get("p" + id))["p" + id] ?? {};
    if (!states.has(id)) states.set(id, stored);
  }
  return states.get(id);
}
async function savePage(id, value) {
  states.set(id, value);
  await session.set({ ["p" + id]: value });
}
async function clearPage(id) {
  const p = await pageState(id);
  const removeRuleIds = [p.pause, p.trial?.allow].filter(Boolean);
  if (removeRuleIds.length) await dnr.updateSessionRules({ removeRuleIds });
  states.delete(id);
  await session.remove("p" + id);
  await chrome.alarms.clear("trial-" + id);
}
async function navigation(d) {
  if (d.frameId !== 0) return;
  if (!web.test(d.url)) pages.delete(d.tabId);
  else pages.set(d.tabId, new URL(d.url));
  await mutate(async () => {
    const key = await pageKey(d.url),
      p = await pageState(d.tabId);
    if (p.key !== key) {
      await clearPage(d.tabId);
      await savePage(d.tabId, {
        key,
        since: d.timeStamp,
        site: pages.get(d.tabId)?.hostname,
      });
    } else if (!p.trial) {
      await savePage(d.tabId, { ...p, since: d.timeStamp });
    }
  });
}
chrome.webNavigation.onBeforeNavigate.addListener((d) => {
  if (d.frameId !== 0) return;
  void mutate(async () => {
    const old = await pageState(d.tabId);
    if ((old.pause || old.trial) && old.key !== (await pageKey(d.url)))
      await clearPage(d.tabId);
  });
});
chrome.webNavigation.onCommitted.addListener(navigation);
chrome.webNavigation.onHistoryStateUpdated.addListener(navigation);
chrome.webNavigation.onReferenceFragmentUpdated.addListener(navigation);
chrome.tabs.onRemoved.addListener((id) => {
  pages.delete(id);
  void mutate(() => clearPage(id));
});
chrome.alarms.onAlarm.addListener((a) => {
  if (a.name === "retry") {
    const active = flushTask;
    if (active) void active.then(() => flush(true));
    else void flush(true);
  }
  if (a.name.startsWith("trial-")) void checkTrial(Number(a.name.slice(6)));
});
chrome.runtime.onStartup.addListener(() => void flush(true));
chrome.runtime.onInstalled.addListener(() => void flush(true));

dnr.onRuleMatchedDebug?.addListener(async ({ rule, request }) => {
  if (request.tabId < 0 || rule.ruleId >= 100000000) return;
  const page = await getTabPage(request.tabId).catch(() => null);
  if (!page || !web.test(request.url)) return;
  const u = new URL(request.url);
  addEvent({
    stamp: now(),
    site: page.hostname,
    path: displayPath(page.pathname),
    target: u.host + displayPath(u.pathname),
    method: request.method.toUpperCase(),
    rule: rule.ruleId,
    kind: "拦截",
  });
});

async function snapshot(tabId) {
  const results = await chrome.scripting.executeScript({
    target: { tabId },
    func: () => {
      const visible = (e) =>
        e.getClientRects().length > 0 &&
        getComputedStyle(e).visibility !== "hidden";
      const count = (s) =>
        Array.from(document.querySelectorAll(s)).slice(0, 250).filter(visible)
          .length;
      return {
        busy: count(
          "[aria-busy=true],[role=progressbar],progress,.loading,.spinner",
        ),
        alerts: count("[role=alert],.error"),
        main: count("main,[role=main],article"),
        controls: count("button:not(:disabled),a[href],input:not(:disabled)"),
        visible: count("h1,h2,p,li,tr,article"),
      };
    },
  });
  return results[0]?.result ?? {};
}
async function matches(tabId, p) {
  const { rulesMatchedInfo } = await dnr.getMatchedRules({
    tabId,
    minTimeStamp: Math.max(p.since ?? 0, Date.now() - 120000),
  });
  const rules = new Map((await blockRules()).map((r) => [r.id, r]));
  const stats = new Map();
  for (const hit of rulesMatchedInfo) {
    const id = hit.rule.ruleId,
      rule = rules.get(id);
    if (!rule || id >= 100000000) continue;
    const info = stats.get(id) ?? {
      rule: id,
      learned: id >= 10000,
      count: 0,
      age: 0,
      terms: [],
    };
    info.count++;
    info.age = Math.max(0, Math.floor((Date.now() - hit.timeStamp) / 1000));
    info.terms = (rule.condition.regexFilter ?? rule.condition.urlFilter ?? "")
      .toLowerCase()
      .split(/[^a-z]+/)
      .filter((s) => tracked.has(s) || business.has(s) || diagnostic.has(s));
    stats.set(id, info);
  }
  return [...stats.values()].sort((a, b) => a.age - b.age);
}
function notice(page, rule, kind) {
  addEvent({
    site: page.hostname,
    path: displayPath(page.pathname),
    target: "",
    stamp: now(),
    method: "",
    rule,
    kind,
  });
  void flush();
}
async function report(id) {
  const page = await getTabPage(id),
    key = await pageKey(page.href),
    state = await pageState(id);
  if (state.trial) return "正在验证上次试放行";
  const candidates = (await matches(id, state)).slice(0, 12);
  if (!candidates.length) return "此页面近两分钟没有匹配的拦截记录";
  const dom = await snapshot(id);
  const answer = await host({ op: "diagnose", dom, candidates });
  if (answer.error) throw Error("本次页面诊断未完成：" + answer.error);
  const ranked = (answer.rules ?? []).filter((id) =>
    candidates.some((c) => c.rule === id),
  );
  if (!ranked.length) return "当前证据不足，保留原规则。可直接暂停此页面。";
  return mutate(async () => {
    const latest = await pageState(id);
    const currentTab = await chrome.tabs.get(id);
    if ((await pageKey(currentTab.url)) !== key || latest.trial || latest.pause)
      return "页面状态已变化，请重新诊断";
    const all = await dnr.getDynamicRules();
    if (
      all.some(
        (r) =>
          r.priority === 1000 &&
          r.condition.topDomains?.some(
            (h) => page.hostname === h || page.hostname.endsWith("." + h),
          ),
      )
    )
      return "此网站已暂停";
    const source = (await blockRules()).find((r) => r.id === ranked[0]);
    if (!source) return "规则已更新，请重新诊断";
    const allow = newId();
    await dnr.updateSessionRules({
      addRules: [
        {
          id: allow,
          priority: 100,
          action: { type: "allow" },
          condition: {
            ...source.condition,
            topDomains: [page.hostname],
            tabIds: [id],
          },
        },
      ],
    });
    await savePage(id, {
      ...latest,
      key,
      site: page.hostname,
      trial: {
        source: source.id,
        allow,
        dom,
        remaining: ranked.slice(1),
        at: now(),
        delivered: false,
      },
    });
    notice(page, source.id, "诊断试放行");
    chrome.alarms.create("trial-" + id, { delayInMinutes: 0.5 });
    return "已试放行一条规则。重试原操作后会检查恢复情况。";
  });
}
async function markTrialDelivery(id, item) {
  const p = await pageState(id);
  if (!p.trial || p.trial.delivered) return;
  const rule = (await blockRules()).find((r) => r.id === p.trial.source);
  if (!rule || !p.trial) return;
  // Use browser-confirmed allow-rule hits as well as a successful response on the same endpoint.
  const u = item.origin + item.path + (item.query ? "?" : ""),
    c = rule.condition;
  let match = c.regexFilter && new RegExp(c.regexFilter).test(u);
  if (c.urlFilter) {
    const filter = c.urlFilter;
    if (filter.startsWith("|") && !filter.startsWith("||")) {
      const target = filter.slice(1);
      match = target.endsWith("|")
        ? u === target.slice(0, -1)
        : target.endsWith("^")
          ? u === target.slice(0, -1) || u === target.slice(0, -1) + "?"
          : u.startsWith(target);
    } else {
      const parts = filter.replace(/^\|\|/, "").replace(/\^$/, "").split("/");
      const domain = parts.shift(),
        dest = new URL(item.origin);
      match =
        (dest.hostname === domain || dest.hostname.endsWith("." + domain)) &&
        item.path.startsWith("/" + parts.join("/"));
    }
  }
  if (
    !match ||
    (c.resourceTypes && !c.resourceTypes.includes(item.type)) ||
    (c.requestMethods && !c.requestMethods.includes(item.method.toLowerCase()))
  )
    return;
  const allowed = await dnr
    .getMatchedRules({ tabId: id, minTimeStamp: p.trial.at * 1000 })
    .catch(() => ({ rulesMatchedInfo: [] }));
  if (!allowed.rulesMatchedInfo.some((h) => h.rule.ruleId === p.trial.allow))
    return;
  await mutate(async () => {
    const fresh = await pageState(id);
    if (fresh.trial?.allow === p.trial.allow)
      await savePage(id, {
        ...fresh,
        trial: { ...fresh.trial, delivered: true },
      });
  });
  setTimeout(() => void checkTrial(id), 1000);
}
async function checkTrial(id, manual = false) {
  return mutate(async () => {
    const p = await pageState(id);
    if (!p.trial) return "";
    const page = await getTabPage(id).catch(() => null);
    if (!page || (await pageKey(page.href)) !== p.key) {
      await clearPage(id);
      return "";
    }
    const after = await snapshot(id).catch(() => ({})),
      t = p.trial;
    const recovered =
      t.delivered && (after.busy < t.dom.busy || after.alerts < t.dom.alerts);
    if (manual || recovered) {
      const rule = (await blockRules()).find((r) => r.id === t.source);
      if (rule)
        await dnr.updateDynamicRules({
          addRules: [
            {
              id: newId(),
              priority: 90,
              action: { type: "allow" },
              condition: { ...rule.condition, topDomains: [page.hostname] },
            },
          ],
        });
      notice(page, t.source, manual ? "用户确认恢复" : "自动纠正");
    } else if (
      t.delivered &&
      t.remaining?.length &&
      now() - t.at >= 25 &&
      (after.busy > 0 || after.alerts > 0)
    ) {
      const candidates = await blockRules();
      const following = t.remaining
        .map((id) => candidates.find((r) => r.id === id))
        .filter(Boolean);
      if (following.length) {
        const next = following[0],
          allow = newId();
        await dnr.updateSessionRules({
          removeRuleIds: [t.allow],
          addRules: [
            {
              id: allow,
              priority: 100,
              action: { type: "allow" },
              condition: {
                ...next.condition,
                topDomains: [page.hostname],
                tabIds: [id],
              },
            },
          ],
        });
        await savePage(id, {
          ...p,
          trial: {
            source: next.id,
            allow,
            dom: after,
            remaining: following.slice(1).map((r) => r.id),
            at: now(),
            delivered: false,
          },
        });
        notice(page, next.id, "切换试放行");
        chrome.alarms.create("trial-" + id, { delayInMinutes: 0.5 });
        return "已试放行下一条候选规则";
      }
      await dnr.updateSessionRules({ removeRuleIds: [t.allow] });
      delete p.trial;
      await savePage(id, p);
      return "候选规则已更新";
    } else if (now() - t.at < 180) {
      chrome.alarms.create("trial-" + id, { delayInMinutes: 0.5 });
      return "等待重试及恢复证据";
    } else notice(page, t.source, "试放行已到期");
    await dnr.updateSessionRules({ removeRuleIds: [t.allow] });
    delete p.trial;
    await savePage(id, p);
    return "试放行已结束";
  });
}
async function pause(id, scope) {
  return mutate(async () => {
    const page = await getTabPage(id);
    if (!page) throw Error("仅支持普通网页");
    if (scope === "page" || scope === "site") {
      const affected =
        scope === "page"
          ? [id]
          : (await chrome.tabs.query({}))
              .filter((t) => {
                if (!t.url || !web.test(t.url)) return false;
                const h = new URL(t.url).hostname;
                return h === page.hostname || h.endsWith("." + page.hostname);
              })
              .map((t) => t.id);
      for (const tabId of affected) {
        const state = await pageState(tabId);
        if (state.trial) {
          await dnr.updateSessionRules({ removeRuleIds: [state.trial.allow] });
          delete state.trial;
          await savePage(tabId, state);
          await chrome.alarms.clear("trial-" + tabId);
        }
      }
    }
    if (scope === "page") {
      const p = await pageState(id),
        key = await pageKey(page.href);
      if (p.pause) {
        await dnr.updateSessionRules({ removeRuleIds: [p.pause] });
        delete p.pause;
      } else {
        p.pause = newId();
        await dnr.updateSessionRules({
          addRules: [
            {
              id: p.pause,
              priority: 1000,
              action: { type: "allow" },
              condition: {
                topDomains: [page.hostname],
                tabIds: [id],
                resourceTypes: allTypes,
              },
            },
          ],
        });
      }
      await savePage(id, { ...p, key, site: page.hostname });
    } else {
      const prior = sitePause(await dnr.getDynamicRules(), page.hostname);
      await dnr.updateDynamicRules(
        prior
          ? { removeRuleIds: [prior.id] }
          : {
              addRules: [
                {
                  id: newId(),
                  priority: 1000,
                  action: { type: "allow" },
                  condition: {
                    topDomains: [page.hostname],
                    resourceTypes: allTypes,
                  },
                },
              ],
            },
      );
    }
  });
}
function sitePause(rules, host) {
  return rules
    .filter(
      (r) =>
        r.priority === 1000 &&
        r.condition.topDomains?.some(
          (h) => host === h || host.endsWith("." + h),
        ),
    )
    .sort(
      (a, b) =>
        b.condition.topDomains[0].length - a.condition.topDomains[0].length,
    )[0];
}
const allTypes = Object.values(dnr.ResourceType);
chrome.runtime.onMessage.addListener((m, s, reply) => {
  if (
    s.id !== chrome.runtime.id ||
    !s.url?.startsWith(chrome.runtime.getURL(""))
  )
    return;
  (async () => {
    if (m.op === "desktop") {
      const r = await host({ op: "openDesktop" });
      return r.error ? { error: r.error } : { note: "已打开桌面记录" };
    }
    const id = m.tabId,
      page = await getTabPage(id);
    if (!page) throw Error("此标签页不支持网页拦截");
    if (m.op === "pause") await pause(id, m.scope);
    if (m.op === "report") return { note: await report(id) };
    if (m.op === "confirm") return { note: await checkTrial(id, true) };
    if (m.op === "state") await flush(true);
    const p = await pageState(id),
      all = await dnr.getDynamicRules();
    const stats = await matches(id, p).catch(() => []);
    return {
      site: page.hostname,
      paused: !!p.pause,
      sitePaused: sitePause(all, page.hostname)?.condition.topDomains[0] ?? "",
      trial: !!p.trial,
      count: stats.reduce((a, b) => a + b.count, 0),
      ...status(),
    };
  })().then(reply, (e) => reply({ error: e.message }));
  return true;
});
