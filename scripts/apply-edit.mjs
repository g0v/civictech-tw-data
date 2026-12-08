#!/usr/bin/env node
/**
 * 把一份「修改申請」寫回 Airtable（實驗中）
 *
 * Airtable 是正本，data/ 是每天被 sync.mjs 整個重寫的鏡像，
 * 所以社群的修改不能改 data/，要改 Airtable。這支腳本讀一份 edit JSON：
 *
 *   {
 *     "dataset": "tech",                  ← 對應 sync.mjs 的 DATASETS slug
 *     "table": "project list",            ← 表名或 tbl id
 *     "record": "recXXXXXXXXXXXXXX",
 *     "changes": [
 *       { "field": "Intro", "from": "舊的簡介", "to": "新的簡介" }   ← field 可以是欄位名或 fld id
 *     ]
 *   }
 *
 * 寫入前先比對 Airtable 現值是否仍等於 from。不相等代表申請送出後有人直接在 Airtable 改過，
 * 整份不寫（不做部分寫入），由人決定。
 *
 * 新增專案：不帶 record、改帶 "create": true，from 一律是 null。
 * 這個 base 的筆數遠超過免費方案上限（2026-12-07 量到 9,754 筆，上限 1,000），不能真的新增一列，
 * 所以改成「找一筆空白列填進去」：專案表裡有 211 筆 2026-05-02 匯入時留下的空白列（只有公式欄位有值）。
 * 已經有同名專案時，當成同一份申請重跑、就寫那一筆，不會再佔一列。
 *
 * 關聯欄位只開放「影響力類別」「標籤」，to 寫選項名稱的陣列，例如 ["19-新聞訊息與媒體識讀"]。
 *
 * 用法：
 *   AIRTABLE_WRITE_PAT=patXXX node scripts/apply-edit.mjs edit.json            ← 只比對，不寫
 *   AIRTABLE_WRITE_PAT=patXXX node scripts/apply-edit.mjs edit.json --apply    ← 真的寫
 *   加 --base appXXX 可以改打沙盒 base（實驗用）
 *
 * PAT scope：data.records:read + data.records:write + schema.bases:read。
 * 跟 sync.mjs 的唯讀 PAT 分開放，唯讀那把外流的代價比較小。
 *
 * 結束碼：0 寫入成功或比對通過、2 衝突、1 其他錯誤（格式、欄位不允許、API 失敗）
 */

import { readFile } from 'node:fs/promises';

const BASES = {
  tech: 'app2R1DOrrO9iysOr',
};

// 只開放純文字欄位。關聯、選項、附件的寫入格式各不相同，也比較容易一改就壞，等這條路跑順再說
const EDITABLE_TYPES = new Set(['singleLineText', 'multilineText', 'url', 'email']);
// 例外：這兩個關聯欄位的選項是固定清單，用名稱對應 record id 不容易出錯（2026-12-07，新增專案要填分類）
const LINK_FIELDS = new Set(['影響力類別', '標籤']);
// 算出來的欄位。判斷「空白列」時不看它們：空白列的 record_id、match 這類公式欄位一定有值
const COMPUTED_TYPES = new Set(['formula', 'rollup', 'count', 'lookup', 'multipleLookupValues', 'autoNumber',
  'createdTime', 'lastModifiedTime', 'createdBy', 'lastModifiedBy', 'button', 'aiText']);

const API = 'https://api.airtable.com/v0';
const PAT = process.env.AIRTABLE_WRITE_PAT;

const args = process.argv.slice(2);
const apply = args.includes('--apply');
const baseFlag = args.indexOf('--base');
const baseOverride = baseFlag >= 0 ? args[baseFlag + 1] : null;
const editPath = args.find((a, i) => !a.startsWith('--') && args[i - 1] !== '--base');

function fail(message, code = 1) {
  console.error(message);
  process.exit(code);
}

async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: { Authorization: `Bearer ${PAT}`, 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  const json = await res.json().catch(() => null);
  if (!res.ok) throw new Error(`Airtable API ${res.status}：${JSON.stringify(json?.error ?? json)}`);
  return json;
}

// Airtable 回傳時會省略空欄位，所以「沒有這個 key」「null」「空字串」視為同一件事
const norm = (v) => (v == null || v === '' ? null : v);
// 關聯欄位比的是「選項名稱的集合」：順序不算，空陣列等於沒填
const normNames = (v) => (!Array.isArray(v) || v.length === 0 ? null : JSON.stringify(v.map((s) => String(s).trim()).sort()));

async function listAll(baseId, tableId, query = '') {
  const out = [];
  let offset;
  do {
    const page = await api('GET', `${API}/${baseId}/${tableId}?pageSize=100&returnFieldsByFieldId=true${query}${offset ? `&offset=${offset}` : ''}`);
    out.push(...page.records);
    offset = page.offset;
  } while (offset);
  return out;
}

// 關聯表的「名稱 ↔ record id」。名稱重複的選項不給用，免得對到錯的那一個
async function linkIndex(baseId, tables, field) {
  const linked = tables.find((t) => t.id === field.options.linkedTableId);
  const records = await listAll(baseId, linked.id, `&fields%5B%5D=${linked.primaryFieldId}`);
  const byId = new Map(), byName = new Map(), dup = new Set();
  for (const r of records) {
    const name = String(r.fields[linked.primaryFieldId] ?? '').trim();
    byId.set(r.id, name);
    if (byName.has(name)) dup.add(name);
    byName.set(name, r.id);
  }
  for (const d of dup) byName.delete(d);
  return { byId, byName };
}

// 新增專案要寫進哪一列：已經有同名的就用那一筆（重跑），否則挑 Grid view 由上往下第一個空白列。
// 不能照 createdTime 排：空白列全是 2026-05-02 同一秒匯入的，同秒時只能比 record id，
// 而 id 是亂數，挑到的列在畫面上會跳到中間（2026-12-08 第一次實測寫進了第 797 列，空白列從 682 開始）。
// 帶 view 參數時 API 照那個 view 的排序回傳，跟管理員在 Airtable 看到的順序一樣。
async function pickRow(baseId, table, changes) {
  const primary = table.fields.find((f) => f.id === table.primaryFieldId);
  const name = changes.find((c) => c.field.id === primary.id)?.to;
  if (!name) fail(`新增專案一定要填「${primary.name}」`);
  const view = table.views.find((v) => v.type === 'grid');
  if (!view) fail(`表「${table.name}」沒有 Grid view，不知道空白列的順序`);
  const records = await listAll(baseId, table.id, `&view=${view.id}`);

  const same = records.filter((r) => String(r.fields[primary.id] ?? '').trim() === name.trim());
  if (same.length > 1) fail(`已經有 ${same.length} 筆叫「${name}」的專案，不知道該寫哪一筆`);
  if (same.length === 1) {
    console.log(`已經有叫「${name}」的專案（${same[0].id}），當成同一份申請重跑，逐欄比對：\n`);
    return same[0].id;
  }

  const editable = new Set(table.fields.filter((f) => !COMPUTED_TYPES.has(f.type)).map((f) => f.id));
  const rows = records.map((r, i) => ({ r, row: i + 1 }));
  const blank = rows.filter(({ r }) => !Object.keys(r.fields).some((id) => editable.has(id)));
  if (!blank.length) fail('專案表沒有空白列了。免費方案不能新增列，要先清出空白列或升級方案');
  console.log(`寫進空白列 ${blank[0].r.id}（「${view.name}」第 ${blank[0].row} 列，還剩 ${blank.length - 1} 筆空白列）\n`);
  return blank[0].r.id;
}

async function main() {
  if (!PAT) fail('缺少 AIRTABLE_WRITE_PAT 環境變數');
  if (!editPath) fail('用法：node scripts/apply-edit.mjs edit.json [--apply] [--base appXXX]');

  const edit = JSON.parse(await readFile(editPath, 'utf8'));
  const baseId = baseOverride ?? BASES[edit.dataset];
  if (!baseId) fail(`不認得的 dataset：${edit.dataset}`);
  if (edit.create) {
    if (edit.record) fail('新增專案的申請不該帶 record');
  } else if (!/^rec[A-Za-z0-9]{14}$/.test(edit.record ?? '')) fail(`record id 格式不對：${edit.record}`);
  if (!Array.isArray(edit.changes) || edit.changes.length === 0) fail('changes 是空的');

  const { tables } = await api('GET', `${API}/meta/bases/${baseId}/tables`);
  const table = tables.find((t) => t.name === edit.table || t.id === edit.table);
  if (!table) fail(`base 裡找不到表：${edit.table}`);

  const changes = [];
  for (const c of edit.changes) {
    const field = table.fields.find((f) => f.name === c.field || f.id === c.field);
    if (!field) fail(`表「${table.name}」裡找不到欄位：${c.field}`);
    if (field.type === 'multipleRecordLinks' && LINK_FIELDS.has(field.name)) {
      if (!Array.isArray(c.to) || !c.to.every((s) => typeof s === 'string')) fail(`欄位「${field.name}」的 to 必須是選項名稱的陣列`);
      const link = await linkIndex(baseId, tables, field);
      const ids = c.to.map((n) => link.byName.get(n.trim()) ?? fail(`「${field.name}」沒有叫「${n}」的選項（或有兩個同名的）`));
      changes.push({ field, link, from: normNames(c.from), to: normNames(c.to), write: ids });
      continue;
    }
    if (!EDITABLE_TYPES.has(field.type)) fail(`欄位「${field.name}」是 ${field.type}，目前不開放修改`);
    if (typeof c.to !== 'string') fail(`欄位「${field.name}」的 to 必須是字串`);
    changes.push({ field, from: norm(c.from), to: norm(c.to), write: norm(c.to) });
  }

  const record = edit.create ? await pickRow(baseId, table, changes) : edit.record;
  console.log(`→ record：${record}`);
  const current = await api(
    'GET',
    `${API}/${baseId}/${table.id}/${record}?returnFieldsByFieldId=true`,
  );

  // 現值已經是 to 的欄位算已套用：同一份申請重跑（例如 Action 重試）不該被當成衝突
  const valueOf = (fields, c) => (c.link
    ? normNames((fields[c.field.id] ?? []).map((id) => c.link.byId.get(id) ?? id))
    : norm(fields[c.field.id]));
  const nowOf = (c) => valueOf(current.fields, c);
  const done = changes.filter((c) => nowOf(c) === c.to);
  const pending = changes.filter((c) => !done.includes(c));
  const conflicts = pending.filter((c) => nowOf(c) !== c.from);
  for (const c of changes) {
    const now = nowOf(c);
    const mark = conflicts.includes(c) ? '✗ 衝突' : done.includes(c) ? '＝ 已套用' : '✓';
    console.log(`${mark} ${c.field.name}`);
    console.log(`    申請時：${JSON.stringify(c.from)}`);
    console.log(`    現在　：${JSON.stringify(now)}`);
    console.log(`    改成　：${JSON.stringify(c.to)}`);
  }
  if (conflicts.length) fail('\n有欄位在申請送出後被改過，整份不寫入。', 2);
  if (pending.length === 0) {
    console.log('\n全部欄位都已經是新值，不需要寫入。');
    return;
  }

  if (!apply) {
    console.log('\n比對通過。這是預演，加 --apply 才會寫入。');
    return;
  }

  // typecast 關掉：值不合欄位型別時寧可失敗，也不要 Airtable 自作主張轉型
  const updated = await api('PATCH', `${API}/${baseId}/${table.id}/${record}`, {
    fields: Object.fromEntries(pending.map((c) => [c.field.id, c.write])),
    returnFieldsByFieldId: true,
    typecast: false,
  });

  // 寫完讀回來核對，不拿「API 回 200」當成功
  const mismatched = pending.filter((c) => valueOf(updated.fields, c) !== c.to);
  if (mismatched.length) {
    fail(`寫入後讀回的值不一致：${mismatched.map((c) => c.field.name).join('、')}`);
  }
  console.log(`\n已寫入 ${pending.length} 個欄位。`);
}

main().catch((err) => fail(err.message));
