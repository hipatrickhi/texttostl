import { defineConfig } from 'vite';
import { createReadStream, readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { previewAnalysis } from './scripts/preview-analysis.js';

const cmaps = fileURLToPath(new URL('./node_modules/pdfjs-dist/cmaps/', import.meta.url));

export default defineConfig({
  plugins: [previewAnalysis(), {
    name: 'pdf-cmaps',
    configureServer(server) {
      server.middlewares.use('/pdf-cmaps', (req, res, next) => {
        const name = req.url?.slice(1);
        if (!name || !/^[\w-]+\.bcmap$/.test(name)) return next();
        const stream = createReadStream(cmaps + name);
        stream.on('error', () => next());
        stream.on('open', () => { res.setHeader('Content-Type', 'application/octet-stream'); stream.pipe(res); });
      });
    },
    generateBundle() {
      for (const name of readdirSync(cmaps).filter((file) => file.endsWith('.bcmap'))) {
        this.emitFile({ type: 'asset', fileName: `pdf-cmaps/${name}`, source: readFileSync(cmaps + name) });
      }
    },
  }],
  server: {
    host: '0.0.0.0', allowedHosts: true, port: 3000, strictPort: true,
  },
  build: { outDir: 'dist', emptyOutDir: true },
});
