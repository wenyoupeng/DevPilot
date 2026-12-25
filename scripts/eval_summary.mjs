#!/usr/bin/env node
// 解析 promptfoo 评测输出 JSON，渲染 Markdown 摘要（CI Step Summary 用）。
// --assert-pass 模式下存在失败用例或结果缺失时以退出码 1 收尾。
import { readFileSync, writeFileSync } from 'node:fs';

const [file, ...flags] = process.argv.slice(2);
const assertPass = flags.includes('--assert-pass');
const sanitizeIdx = flags.indexOf('--sanitize');
const sanitizeOut = sanitizeIdx >= 0 ? flags[sanitizeIdx + 1] : null;

function load(path) {
  try {
    return JSON.parse(readFileSync(path, 'utf-8'));
  } catch {
    return null;
  }
}

const data = file ? load(file) : null;
const results = data?.results?.results ?? data?.results ?? null;

if (!Array.isArray(results) || results.length === 0) {
  console.log('## 检索评测\n\n❌ 结果文件缺失或为空，评测未能正常执行。\n');
  if (assertPass) process.exit(1);
  process.exit(0);
}

const rows = results.map((r) => {
  const success = r.success === true;
  const desc = r.testCase?.description || r.vars?.query || r.testCase?.vars?.query || '(未命名)';
  const id = r.testCase?.id || r.testCase?.vars?.id || r.testCase?.metadata?.id || r.vars?.id || '';
  const latency = r.latencyMs ?? r.latency_ms ?? null;
  const reason = r.gradingResult?.reason || r.failureReason || '';
  const query = r.vars?.query || r.testCase?.vars?.query || '';
  const scores = r.namedScores || {};
  const matches = r.response?.output?.structured?.matches || [];
  const top3 = matches.slice(0, 3).map((m) => m?.path || '?');
  const expected = r.vars?.expected_path || r.testCase?.vars?.expected_path || '';
  return {
    success, desc, id, latency, reason, query, expected, top3,
    hit1: scores.hit_at_1, hit3: scores.hit_at_3, toolOk: scores.tool_ok,
  };
});

const passed = rows.filter((r) => r.success).length;
const total = rows.length;
const rate = ((passed / total) * 100).toFixed(1);
const failed = rows.filter((r) => !r.success);
const latencies = rows.map((r) => r.latency).filter((x) => typeof x === 'number');
const avgLatency = latencies.length
  ? Math.round(latencies.reduce((a, b) => a + b, 0) / latencies.length)
  : null;

const lines = [
  '## 检索基准评测（生产）',
  '',
  `**${failed.length === 0 ? '✅' : '❌'} 通过率 ${passed}/${total}（${rate}%）**` +
    (avgLatency ? ` · 平均延迟 ${avgLatency}ms` : ''),
  '',
];

const esc = (x) => String(x).replaceAll('|', '\\|');
const short = (x, n) => {
  // 保留末两段路径(项目/文件名),区分不同项目下的同名文档
  const parts = String(x).split('/').filter(Boolean);
  const t = parts.length >= 2 ? parts.slice(-2).join('/') : String(x);
  return t.length > n ? t.slice(0, n) + '…' : t;
};

lines.push(
  '### 逐题明细',
  '',
  '| 用例 | 问题 | 期望文档 | 实际前三命中 | hit@1 | hit@3 |',
  '|---|---|---|---|---|---|',
);
for (const r of rows) {
  const top = r.top3.length ? r.top3.map((p) => short(p, 40)).join('<br>') : '(无命中)';
  const h1 = r.hit1 === 1 ? '✅' : r.hit1 === 0 ? '❌' : '-';
  const h3 = r.hit3 === 1 ? '✅' : r.hit3 === 0 ? '❌' : '-';
  lines.push(
    `| ${r.id || '-'} | ${esc(short(r.query, 30))} | ${esc(short(r.expected, 40))} | ${esc(top)} | ${h1} | ${h3} |`,
  );
}
lines.push('');

if (failed.length > 0) {
  lines.push('### 失败原因', '');
  for (const f of failed.slice(0, 20)) {
    lines.push(`- **${f.id || f.desc}**：${String(f.reason).slice(0, 140)}`);
  }
  lines.push('');
}

console.log(lines.join('\n'));

if (sanitizeOut) {
  // 仓库公开可见 artifact：剥离一切可能含语料原文的字段，只留元数据。
  const slim = {
    meta: { exportedAt: new Date().toISOString(), note: 'sanitized: 生产语料摘录已剥离' },
    total,
    passed,
    results: rows.map((r) => ({
      success: r.success,
      id: r.id || null,
      description: String(r.desc).slice(0, 120),
      latencyMs: r.latency,
    })),
  };
  writeFileSync(sanitizeOut, JSON.stringify(slim, null, 2));
}

if (assertPass && failed.length > 0) {
  process.exit(1);
}
