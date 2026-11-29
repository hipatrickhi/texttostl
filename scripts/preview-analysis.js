import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const maxBody = 80000;

export function previewAnalysis() {
  let active = 0;
  return {
    name: 'workbench-preview-analysis',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        if (req.url?.split('?')[0] !== '/api/analyze') return next();
        const json = (status, data) => {
          if (res.destroyed || res.writableEnded) return;
          res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
          res.end(JSON.stringify(data));
        };
        if (req.method !== 'POST') return json(405, { error: '설계 분석 요청이 아니에요.' });
        const contentLength = Number(req.headers['content-length']);
        if (!Number.isSafeInteger(contentLength) || contentLength < 0 || contentLength > maxBody) {
          req.resume();
          return json(413, { error: '설계 내용을 줄여서 다시 시도해 주세요.' });
        }
        if (active >= 4) { req.resume(); return json(503, { error: '분석이 밀려 있어요. 잠시 후 다시 시도해 주세요.' }); }
        active++;
        const python = spawn('python3', ['-m', 'hwcopilot.services.workbench'], {
          cwd: root, env: { PATH: process.env.PATH, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' },
          stdio: ['pipe', 'pipe', 'ignore'], timeout: 8000, killSignal: 'SIGKILL',
        });
        let output = '', failed = false;
        const fail = () => {
          failed = true;
          json(503, { error: '설계 분석을 연결하지 못했어요. 잠시 후 다시 시도해 주세요.' });
        };
        python.once('error', fail);
        python.stdin.on('error', fail);
        python.stdout.setEncoding('utf8').on('data', (chunk) => {
          output += chunk;
          if (output.length > 262144) { fail(); python.kill('SIGKILL'); }
        });
        python.once('close', (code) => {
          active--;
          if (failed) return;
          if (code !== 0) return fail();
          try { const { status, data } = JSON.parse(output); json(status, data); } catch { fail(); }
        });
        res.once('close', () => { if (!res.writableEnded) python.kill('SIGKILL'); });
        req.once('error', () => { fail(); python.kill('SIGKILL'); });
        req.pipe(python.stdin);
      });
    },
  };
}
