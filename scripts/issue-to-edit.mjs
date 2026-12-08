// 把「修改專案」的 issue（.github/ISSUE_TEMPLATE/edit-project.yml）轉成一份修改申請 edits/issue-{編號}.json，
// 交給 workflow 開 PR。合併之後由 apply-edit.mjs 寫回 Airtable。
// 「新增專案」的 issue（new-project.yml）走同一條路，申請檔帶 "create": true、不帶 record，
// 寫回時填進專案表的空白列（見 apply-edit.mjs）。
//
// 申請裡記下每個欄位「申請時的值」（from），寫回時拿它跟 Airtable 比對，偵測期間有沒有人直接改過。
// from 取自公開的鏡像（data.civictech.tw），不打 Airtable：這一步不需要任何 token，
// 鏡像最多晚一天，晚到的那一天由寫回時的比對兜住。
//
// issue 內容是任何人都能寫的，所以這裡只做白名單：
//   - 只認得表單上有的欄位，其他一律忽略
//   - 網址要符合格式、專案代號要真的存在，不然整張 issue 回報錯誤、不開 PR
//   - 寫入的路徑只會是 edits/issue-{編號}.json
//
// 用法（workflow 裡）：node scripts/issue-to-edit.mjs "$GITHUB_EVENT_PATH"
// 結果寫到 issue-result.json：{ ok, files, title, body } 或 { ok: false, errors }
// PROJECTS_SOURCE 可以換成別的網址或本機路徑（測試用），預設是正式的鏡像

import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const PROJECTS_SOURCE = process.env.PROJECTS_SOURCE || 'https://data.civictech.tw/v0/tech/projects.json';

// 表單上的標題 → 表單欄位
const LABELS = {
  '專案代號': 'project_id', '專案名稱': 'name', '英文名稱': 'name_en', '簡介': 'intro',
  '官方網站': 'website', '原始碼': 'github', '專案文件': 'document', 'Facebook': 'facebook',
  '為什麼要改': 'reason',
  // 新增專案的表單才有
  '討論的地方': 'venue', '影響力類別': 'categories', '補充說明': 'note',
};
// 表單欄位 → Airtable 欄位。apply-edit.mjs 另外會擋掉非純文字的欄位
const TO_AIRTABLE = {
  name: 'project name', name_en: 'project name EN', intro: 'Intro',
  website: 'Website URL', github: 'github', document: 'document', facebook: 'Facebook Page Link',
};
// 「討論的地方」不在上面：要先判斷是 Slack 頻道還是網址，才知道寫進哪一欄（見 classifyVenue）
const URL_FIELDS = new Set(['website', 'github', 'document', 'facebook']);
// civictech.tw 用這三個欄位算專案頁網址（civictech.tw 的 src/lib/projects.ts baseSlug）
const SLUG_FIELDS = new Set(['name', 'name_en', 'github']);
const EMAIL_RE = /[\w.+-]+@[\w-]+\.[\w.]{2,}/;
const PHONE_RE = /\b09\d{2}[-\s]?\d{3}[-\s]?\d{3}\b|\b0[2-8][-\s]?\d{6,8}\b/;
const FIELD_NAME = Object.fromEntries(Object.entries(LABELS).map(([label, key]) => [key, label]));

export function parseIssueBody(body) {
  const out = {};
  for (const part of `\n${body ?? ''}`.split(/\n### /).slice(1)) {
    const nl = part.indexOf('\n');
    const label = part.slice(0, nl).trim();
    const value = part.slice(nl + 1).trim();
    const key = LABELS[label];
    if (key && value && value !== '_No response_') out[key] = value;
  }
  return out;
}

function validate(f, errors) {
  const v = {};
  for (const [k, raw] of Object.entries(f)) {
    const s = raw.trim();
    if (k === 'project_id') {
      if (!/^rec[A-Za-z0-9]{14}$/.test(s)) errors.push(`專案代號的格式不對：「${s}」`);
      else v[k] = s;
    } else if (URL_FIELDS.has(k)) {
      if (!/^https?:\/\/\S+$/.test(s)) errors.push(`「${FIELD_NAME[k]}」要以 http:// 或 https:// 開頭，現在是「${s}」`);
      else v[k] = s.slice(0, 500);
    } else if (k === 'intro' || k === 'reason' || k === 'note') {
      v[k] = s.slice(0, 2000);
    } else if (k === 'venue') {
      v[k] = s.slice(0, 500);
    } else if (k === 'categories') {
      // 用逗號分（半形全形都收）。分類名稱裡只有頓號「、」，不會被切開；編號與名稱的對應在 handleNew 做
      v[k] = s.split(/\s*[,，]\s*/).map((c) => c.trim()).filter(Boolean);
    } else {
      v[k] = s.replace(/\s+/g, ' ').slice(0, 200);
    }
  }
  return v;
}

async function loadProjects() {
  const text = /^https?:\/\//.test(PROJECTS_SOURCE)
    ? await (await fetch(PROJECTS_SOURCE)).text()
    : await readFile(PROJECTS_SOURCE, 'utf8');
  return JSON.parse(text);
}

async function author(issue) {
  const login = issue.user?.login;
  const relation = {
    OWNER: '擁有者', MEMBER: 'g0v 組織成員', COLLABORATOR: '協作者', CONTRIBUTOR: '貢獻過這個 repo',
    FIRST_TIME_CONTRIBUTOR: '第一次貢獻', FIRST_TIMER: '第一次在 GitHub 上貢獻', NONE: '第一次來',
  }[issue.author_association] ?? issue.author_association;
  let age = '';
  try {
    const r = await fetch(`https://api.github.com/users/${login}`, { headers: process.env.GH_TOKEN ? { Authorization: `Bearer ${process.env.GH_TOKEN}` } : {} });
    const u = await r.json();
    if (u.created_at) {
      const days = Math.floor((Date.now() - Date.parse(u.created_at)) / 864e5);
      age = days < 30 ? `，**帳號建立才 ${days} 天**` : `，帳號建立於 ${u.created_at.slice(0, 10)}`;
    }
  } catch {}
  return `@${login}（${relation}${age}）`;
}

const show = (v) => (v == null || v === '' ? '（空）' : String(v).replace(/\|/g, '\\|').replace(/\n+/g, ' '));

// g0v Slack 的頻道清單：封存站首頁每個頻道的 title 屬性是 Slack 給的完整 JSON（名稱、ID、建立時間）。
// 公開、不用 token。新開的頻道幾天內就會出現（2026-12-08 看到 12/02 建的）；私人頻道永遠不會有。
// 連不上就回 null，呼叫端改成「沒能核對」，不擋下送出
const SLACK_INDEX = process.env.SLACK_INDEX_SOURCE || 'https://g0v-slack-archive.g0v.ronny.tw/';
const unescapeHtml = (s) => s.replace(/&quot;/g, '"').replace(/&#0?39;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
export async function loadSlackChannels(source = SLACK_INDEX) {
  try {
    const html = /^https?:\/\//.test(source) ? await (await fetch(source)).text() : await readFile(source, 'utf8');
    const byName = new Map(), byId = new Map();
    for (const m of html.matchAll(/title="(\{[^"]*\})"/g)) {
      let c;
      try { c = JSON.parse(unescapeHtml(m[1])); } catch { continue; }
      if (!c.is_channel || !c.name) continue;
      byName.set(c.name.toLowerCase(), c.name);
      byId.set(c.id, c.name);
    }
    return byName.size ? { byName, byId } : null;
  } catch {
    return null;
  }
}

// 「討論的地方」寫進哪一欄：Slack 頻道（#名稱、頻道網址、封存站網址）→ slack channel，其他網址 → non-slack。
// Slack 網址很常見：在 Slack 裡「複製連結」拿到的就是它，所以不能只看開頭有沒有 #
export function classifyVenue(raw, channels) {
  const v = raw.trim();
  const id = v.match(/(?:slack\.com\/archives\/|slack\.com\/client\/T\w+\/|g0v-slack-archive\.g0v\.ronny\.tw\/index\/channel\/)([CG][A-Z0-9]+)/)?.[1];
  if (id) {
    const name = channels?.byId.get(id);
    if (name) return { field: 'slack channel', to: name };
    return { error: `「討論的地方」是 Slack 頻道網址，但${channels ? '對不到是哪個公開頻道' : '這次沒能連上 g0v Slack 封存站'}，請改填「#頻道名稱」` };
  }
  if (/^https?:\/\/\S+$/.test(v)) return { field: 'non-slack', to: v };
  const name = v.replace(/^#/, '');
  if (/^[\p{L}\p{N}_-]{1,80}$/u.test(name)) {
    if (!channels) return { field: 'slack channel', to: name, warn: `這次沒能連上 g0v Slack 封存站，沒核對 #${name} 是否存在。` };
    const hit = channels.byName.get(name.toLowerCase());
    if (hit) return { field: 'slack channel', to: hit };
    return { field: 'slack channel', to: name, warn: `g0v Slack 封存站找不到 #${name}：新開的頻道可能還沒收錄，也可能打錯字或是私人頻道。` };
  }
  return { error: `「討論的地方」請填 g0v Slack 頻道（#頻道名稱）或討論區的網址，現在是「${v}」` };
}

// civictech.tw/new 勾的影響力類別寫在補充說明的這一行（GitHub 的下拉選單不吃網址參數）
const NOTE_CATEGORIES = /^建議影響力類別[:：]\s*(.+)$/m;

const normUrl = (u) => (u ?? '').trim().toLowerCase().replace(/^https?:\/\/(www\.)?/, '').replace(/\/+$/, '');

// 跟 sync.mjs 的個資掃描同一組規則：那邊掃到沒審過的會讓整個同步失敗，所以合併前就要知道
const hasPii = (text) => text.split(/\s+/).some((t) => !/https?:\/\//.test(t) && (EMAIL_RE.test(t) || PHONE_RE.test(t)));

async function handleNew(issue, projects) {
  const errors = [];
  const f = validate(parseIssueBody(issue.body), errors);
  if (!f.name) errors.push('缺少「專案名稱」');
  if (!f.intro) errors.push('缺少「簡介」');

  // 同名的直接擋：寫回時同名會被當成同一筆（重跑），等於改到別人的專案
  const same = f.name && projects.records.find((r) => (r.fields['project name'] ?? '').trim().toLowerCase() === f.name.toLowerCase());
  if (same) errors.push(`已經有叫「${same.fields['project name'].trim()}」的專案（\`${same.id}\`）。要更正它的資料，請從 civictech.tw 專案頁的「建議修改」進來`);
  const known = new Set(projects.records.flatMap((r) => (r.fields['影響力類別'] ?? []).map((c) => c.name)));
  // 影響力類別可以填完整名稱（civictech.tw/new 帶過來的）、編號（「19」）或去掉編號的名稱（「新聞訊息與媒體識讀」）
  const resolveCategory = (c) => known.has(c) ? c
    : [...known].find((k) => (/^\d+$/.test(c) && k.startsWith(`${c}-`)) || k.replace(/^\d+-(SDGS-)?/, '') === c);
  const warn = [];
  // 下拉選單的值一定認得；補充說明那一行是人可以改的文字，認不得的只提醒、不擋
  const fromNote = f.note?.match(NOTE_CATEGORIES)?.[1].split(/\s*[,，]\s*/).filter(Boolean) ?? [];
  const cats = [];
  for (const c of f.categories ?? []) {
    const r = resolveCategory(c);
    if (r) cats.push(r); else errors.push(`不認得的影響力類別：「${c}」`);
  }
  for (const c of fromNote) {
    const r = resolveCategory(c);
    if (r) cats.push(r); else warn.push(`補充說明裡的「建議影響力類別」有一個認不得：「${c}」，沒有寫進申請檔。`);
  }
  f.categories = [...new Set(cats)];

  let venue;
  if (f.venue) {
    venue = classifyVenue(f.venue, await loadSlackChannels());
    if (venue.error) errors.push(venue.error);
    if (venue.warn) warn.push(venue.warn);
  }
  if (errors.length) return { ok: false, errors };

  const changes = Object.entries(TO_AIRTABLE)
    .filter(([k]) => f[k])
    .map(([k, field]) => ({ key: k, field, from: null, to: f[k] }));
  if (venue) changes.push({ key: 'venue', field: venue.field, from: null, to: venue.to });
  if (f.categories.length) changes.push({ key: 'categories', field: '影響力類別', from: null, to: f.categories });

  const edit = {
    dataset: 'tech',
    table: 'project list',
    create: true,
    issue: issue.number,
    changes: changes.map(({ field, from, to }) => ({ field, from, to })),
  };

  const lines = [`由 #${issue.number} 自動產生，送出的人：${await author(issue)}`, ''];
  lines.push('| 欄位 | 值 |', '|---|---|');
  for (const c of changes) lines.push(`| ${FIELD_NAME[c.key]} | ${show(Array.isArray(c.to) ? c.to.join('、') : c.to)} |`);
  lines.push('');
  // 網址相同不一定是重複（同一個組織的 GitHub），所以只提醒
  for (const k of ['website', 'github']) {
    const hit = f[k] && projects.records.find((r) => normUrl(r.fields[TO_AIRTABLE[k]]) === normUrl(f[k]));
    if (hit) warn.push(`「${FIELD_NAME[k]}」跟已收錄的「${hit.fields['project name']}」（\`${hit.id}\`）一樣，確認不是重複收錄。`);
  }
  const pii = changes.filter((c) => typeof c.to === 'string' && hasPii(c.to));
  if (pii.length) {
    warn.push(`「${pii.map((c) => FIELD_NAME[c.key]).join('、')}」裡有像 email 或電話的字串。**合併後同步的個資掃描會擋下整個匯出**，除非先把它加進 sync.mjs 的 PII_REVIEWED。`);
  }
  if (warn.length) lines.push('### 合併前請注意', '', ...warn.map((w) => `- ${w}`), '');
  if (f.note) lines.push(`**補充說明**（不會寫進資料庫）：${f.note.replace(/\n+/g, ' ').slice(0, 1000)}`, '');
  lines.push(
    '---',
    '### 給管理員',
    '',
    `- **要補標籤或 AI 介紹**：到 **Files changed**，在 \`edits/issue-${issue.number}.json\` 右上角的「⋯」選 **Edit file**，把下面幾項加進 \`changes\` 陣列（不需要的刪掉），commit 到這個分支。`,
    '  補過之後，投稿人再改 issue 也不會蓋掉你的修改，機器人會改成在 issue 留言。',
    '- **合併**：寫進專案表 Grid view 由上往下第一個空白列，寫進哪一筆會留言在這個 PR；下週一同步後出現在 civictech.tw。',
    '- **不採用**：直接關掉這個 PR。',
    '',
    '<details><summary>要加進 changes 的格式</summary>',
    '',
    '```json',
    '{ "field": "標籤", "from": null, "to": ["預算決算", "對策_視覺化 / 易讀版 / 儀表板"] },',
    '{ "field": "AI insight", "from": null, "to": "做什麼：…\\n給誰、解決什麼：…\\n怎麼運作：…\\n討論在哪裡：…" },',
    '{ "field": "AI insight sources", "from": null, "to": "https://…\\nhttps://…" },',
    '{ "field": "AI insight generated", "from": null, "to": "YYYY-MM-DD" }',
    '```',
    '',
    '標籤要用標籤表上的完整名稱；換行寫成 `\\n`；前一項的結尾要補逗號。',
    '',
    '</details>',
    '', `Closes #${issue.number}`,
  );

  return {
    ok: true,
    files: [[`edits/issue-${issue.number}.json`, edit]],
    title: `新增：${f.name}`.slice(0, 120),
    body: lines.join('\n'),
  };
}

export async function handle(issue, projects) {
  const labels = (issue.labels ?? []).map((l) => (typeof l === 'string' ? l : l.name));
  if (labels.includes('新增專案')) return handleNew(issue, projects);
  if (!labels.includes('修改專案')) return { ok: false, errors: ['這張 issue 沒有「修改專案」或「新增專案」標籤'] };
  const errors = [];
  const f = validate(parseIssueBody(issue.body), errors);

  if (!f.project_id) errors.push('缺少「專案代號」');
  const record = projects.records.find((r) => r.id === f.project_id);
  if (f.project_id && !record) errors.push(`找不到專案代號「${f.project_id}」，請從 civictech.tw 專案頁的「建議修改」進來`);
  if (errors.length) return { ok: false, errors };

  // 值跟現在一樣的欄位不列：表單常被整份預填，送出時只有一兩格真的有改
  const changes = Object.entries(TO_AIRTABLE)
    .filter(([k, field]) => f[k] && f[k] !== (record.fields[field] ?? '').trim())
    .map(([k, field]) => ({ key: k, field, from: record.fields[field] ?? null, to: f[k] }));
  const venueWarn = [];
  if (f.venue) {
    const venue = classifyVenue(f.venue, await loadSlackChannels());
    if (venue.error) return { ok: false, errors: [venue.error] };
    if (venue.warn) venueWarn.push(venue.warn);
    const now = String(record.fields[venue.field] ?? '').trim().replace(/^#/, '');
    if (venue.to !== now) changes.push({ key: 'venue', field: venue.field, from: record.fields[venue.field] ?? null, to: venue.to });
  }
  if (!changes.length) return { ok: false, errors: ['沒有填任何跟現在不一樣的欄位'] };

  const edit = {
    dataset: 'tech',
    table: 'project list',
    record: record.id,
    issue: issue.number,
    changes: changes.map(({ field, from, to }) => ({ field, from, to })),
  };

  const name = record.fields['project name']?.trim() || record.id;
  const lines = [`由 #${issue.number} 自動產生，送出的人：${await author(issue)}`, ''];
  lines.push(`**專案**：${name}（\`${record.id}\`）`, '');
  lines.push('| 欄位 | 現在 | 改成 |', '|---|---|---|');
  for (const c of changes) lines.push(`| ${FIELD_NAME[c.key]} | ${show(c.from)} | **${show(c.to)}** |`);
  lines.push('');
  const warn = [...venueWarn];
  // 專案頁的「討論在哪裡」主要來自 AI insight 第四行，改了討論處，那一行也要跟著改，不然頁面還是舊的
  if (changes.some((c) => c.key === 'venue')) {
    warn.push('改到討論的地方：合併前請把這筆的 AI insight「討論在哪裡」那一行也一起更新（加進同一份申請檔）。');
  }
  if (changes.some((c) => SLUG_FIELDS.has(c.key))) {
    warn.push('改到名稱、英文名稱或原始碼網址，**civictech.tw 上這個專案頁的網址可能會跟著變**，舊連結會失效。');
  }
  const pii = changes.filter((c) => hasPii(c.to));
  if (pii.length) {
    warn.push(`「${pii.map((c) => FIELD_NAME[c.key]).join('、')}」裡有像 email 或電話的字串。**合併後同步的個資掃描會擋下整個匯出**，除非先把它加進 sync.mjs 的 PII_REVIEWED。`);
  }
  if (warn.length) lines.push('### 合併前請注意', '', ...warn.map((w) => `- ${w}`), '');
  lines.push(
    `**理由**：${(f.reason ?? '').replace(/\n+/g, ' ').slice(0, 1000)}`, '', '---',
    '合併後會寫回 Airtable，結果留言在這個 PR 上；下週一同步後出現在 civictech.tw。',
    '「現在」是申請送出時鏡像上的值。如果期間有人直接在 Airtable 改過，寫回時會偵測到、整份不寫。',
    '不採用的話直接關掉這個 PR。', '', `Closes #${issue.number}`,
  );

  return {
    ok: true,
    files: [[`edits/issue-${issue.number}.json`, edit]],
    title: `修改：${issue.title.replace(/^修改[:：]\s*/, '') || name}`.slice(0, 120),
    body: lines.join('\n'),
  };
}

async function main() {
  const event = JSON.parse(await readFile(process.argv[2], 'utf8'));
  const result = await handle(event.issue, await loadProjects());
  if (result.ok) {
    for (const [file, data] of result.files) {
      await mkdir(path.join(ROOT, path.dirname(file)), { recursive: true });
      await writeFile(path.join(ROOT, file), JSON.stringify(data, null, 2) + '\n');
    }
    result.files = result.files.map(([f]) => f);
  }
  await writeFile(path.join(ROOT, 'issue-result.json'), JSON.stringify(result, null, 2));
  console.log(result.ok ? `OK：${result.files.join(', ')}` : `不開 PR：${result.errors.join('；')}`);
}

if (fileURLToPath(import.meta.url) === path.resolve(process.argv[1] ?? '')) await main();
