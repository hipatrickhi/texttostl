import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// 개발: 화면은 vite(5173)가 띄우고, /api 는 Python 엔진 서버(python -m hwcopilot.site, 8000)로 넘긴다.
// 배포: npm run build 로 만든 dist 를 같은 Python 서버가 함께 내보낸다 (화면과 API 가 한 주소).
const api = process.env.HWCOPILOT_API ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // /p/<id> 와 /static/ 은 엔진 상세 화면(hwcopilot/web)이다. "^" 로 시작해야 그 경로만 넘어간다.
  server: { port: 5173, proxy: { "/api": api, "^/p/": api, "^/static/": api } },
});
