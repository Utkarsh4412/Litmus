/** Replay the recorded local demo and verified leaderboard in the built UI. */
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { mkdir, readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import { dirname, extname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const dist = resolve(root, 'frontend/dist');
const docs = resolve(root, 'docs/images');
const frames = resolve(root, '.benchmark-cache/release-media');
const require = createRequire(resolve(root, 'frontend/package.json'));
const { chromium } = require('playwright');
const localPython = resolve(root, process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python');
const python = process.env.LITMUS_PYTHON || (existsSync(localPython) ? localPython : 'python');
const source = JSON.parse(readFileSync(resolve(root, 'results/litmus-local-demo-capture.json'), 'utf-8'));
const demo = source.api_smoke;
const leaderboard = JSON.parse(execFileSync(python, ['-c', [
  'from pathlib import Path',
  'from litmus.evaluation.benchmark_results import BenchmarkResults, read_benchmarks',
  "runs = read_benchmarks(Path('results'))",
  "files = {'hotpotqa-wide-retrieval-local-wide-1024.json', 'hotpotqa-groq-free-v4.json'}",
  'selected = [run for run in runs.results if run.file in files]',
  'assert len(selected) == 2 and all(len(run.benchmark.rows) == 8 for run in selected)',
  "print(BenchmarkResults(results=sorted(selected, key=lambda row: not row.file.startswith('hotpotqa-wide-')), invalid_files=0).model_dump_json())",
].join('\n')], { cwd: root, env: { ...process.env, PYTHONPATH: resolve(root, 'backend/src'), PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8' }));
const api = new Map([
  ['/ask', { ...demo.ask, question: demo.question }],
  ['/compare/strategies', { question: demo.question, results: demo.compare }],
  ['/health', { status: 'ok', auth_required: false, providers: { local: true },
    capabilities: { graph: { enabled: true }, graph_build: { enabled: true }, agentic: { enabled: true } } }],
  ['/ingest/stats', { indexed_chunks: demo.indexed_chunks }],
  ['/eval/benchmark-results', leaderboard],
]);
const types = { '.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css',
  '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
const server = createServer(async (request, response) => {
  const url = new URL(request.url, 'http://127.0.0.1');
  try {
    if (url.pathname.startsWith('/api/')) {
      const value = api.get(url.pathname.slice(4));
      response.writeHead(value ? 200 : 404, { 'Content-Type': 'application/json' });
      response.end(JSON.stringify(value ?? { detail: 'Route unavailable in the recorded demo' }));
      return;
    }
    const asset = url.pathname.startsWith('/assets/') ? resolve(dist, `.${url.pathname}`) : resolve(dist, 'index.html');
    const body = await readFile(asset);
    response.writeHead(200, { 'Content-Type': types[extname(asset)] ?? 'application/octet-stream' });
    response.end(body);
  } catch {
    response.writeHead(404).end();
  }
});

await mkdir(docs, { recursive: true });
await mkdir(frames, { recursive: true });
await new Promise((ok, fail) => server.once('error', fail).listen(0, '127.0.0.1', ok));
const origin = `http://127.0.0.1:${server.address().port}`;
let browser;
try {
  browser = await chromium.launch({ headless: true, ...(process.platform === 'win32' ? { channel: 'msedge' } : {}) });
  const page = await browser.newPage({ viewport: { width: 1440, height: 930 }, colorScheme: 'dark',
    reducedMotion: 'reduce', locale: 'en-US' });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => route.request().url().startsWith(origin) ? route.continue() : route.abort());
  const shot = (path) => page.screenshot({ path, type: 'jpeg', quality: 82, animations: 'disabled' });

  await page.goto(origin);
  await page.getByRole('textbox', { name: 'Ask' }).fill(demo.question);
  await shot(resolve(frames, 'ask-input.jpg'));
  await page.getByRole('button', { name: 'Ask', exact: true }).click();
  await page.locator('[data-evidence-score]').first().waitFor();
  await page.getByText(/bm25\.md/).first().waitFor();
  await page.waitForFunction(() => !document.querySelector('.answer-visuals [aria-busy="true"]'));
  await shot(resolve(docs, 'ask.jpg'));

  await page.goto(`${origin}/compare`);
  await page.locator('textarea').first().fill(demo.question);
  await page.getByRole('button', { name: 'Compare', exact: true }).click();
  await page.locator('.strategy-sheet [data-evidence-score]').nth(2).waitFor();
  await page.waitForFunction(() => !document.querySelector('.answer-visuals [aria-busy="true"]'));
  await page.locator('.strategy-sheet').first().evaluate(element => element.scrollIntoView({ block: 'start' }));
  await shot(resolve(docs, 'compare.jpg'));

  await page.goto(`${origin}/eval?tab=results`);
  await page.getByText(/hotpotqa-wide-retrieval-local-wide-1024\.json/).first().waitFor();
  await page.getByText('Agentic (rule-based)', { exact: true }).first().waitFor();
  await shot(resolve(docs, 'leaderboard.jpg'));
  if (errors.length > 0) throw new Error(errors.join('\n'));
  execFileSync(python, ['-c', [
    'from pathlib import Path',
    'from PIL import Image',
    'import sys',
    'images = []',
    'for name in sys.argv[2:]:',
    '    with Image.open(name) as image:',
    '        image.thumbnail((800, 520), Image.Resampling.LANCZOS)',
    '        images.append(image.convert("RGB").quantize(colors=96))',
    'images[0].save(Path(sys.argv[1]), save_all=True, append_images=images[1:], optimize=True,',
    '               duration=[900, 1700, 1800, 2300], loop=0)',
  ].join('\n'), resolve(docs, 'demo.gif'), resolve(frames, 'ask-input.jpg'),
  ...['ask', 'compare', 'leaderboard'].map(name => resolve(docs, `${name}.jpg`))], { cwd: root });
  console.log('Captured Ask, Compare, and leaderboard with recorded demo responses and verified results.');
} finally {
  await browser?.close();
  await new Promise(ok => server.close(ok));
}
