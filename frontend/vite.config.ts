import { defineConfig, loadEnv, type ProxyOptions } from 'vite';
import react from '@vitejs/plugin-react';
import { importMapCsp, resourceIntegrity } from '../scripts/frontend-integrity.mjs';
import { feedbackSessionGuard } from './feedback-proxy';
import { version } from './package.json';

const headers = { 'X-Frame-Options': 'DENY', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'Cache-Control': 'no-store',
  'Permissions-Policy': 'camera=(), microphone=(), geolocation=()' };
const contentSecurityPolicy = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'";
export default defineConfig(({ mode, isPreview }) => {
  const apiPort = Number(loadEnv(mode, '.', 'BOILER_API_PORT').BOILER_API_PORT ?? '8000');
  if (!Number.isInteger(apiPort) || apiPort < 1024 || apiPort > 65535) throw new Error('Invalid BOILER_API_PORT');
  const hubPort = Number(loadEnv(mode, '.', 'FEEDBACK_HUB_PORT').FEEDBACK_HUB_PORT ?? '4000');
  const projectKey = loadEnv(mode, '.', 'FEEDBACK_PROJECT_KEY').FEEDBACK_PROJECT_KEY ?? 'boiler-ops-agent';
  if (!Number.isInteger(hubPort) || hubPort < 1024 || hubPort > 65535 || !/^[a-z0-9][a-z0-9-]{0,119}$/.test(projectKey)) throw new Error('Invalid feedback integration configuration');
  const proxyKey = loadEnv(mode, '.', 'FEEDBACK_PROXY_SECRET').FEEDBACK_PROXY_SECRET;
  if (proxyKey && proxyKey.length < 32) throw new Error('Invalid feedback proxy configuration');
  const proxy: Record<string, ProxyOptions> = { '/api': { target: `http://127.0.0.1:${apiPort}`, ws: true },
    '^/feedback-api/v1(?:/|$)': { target: `http://127.0.0.1:${hubPort}`, rewrite: (path) => path.replace(/^\/feedback-api\/v1(?=\/|$)/, '/api/v1') } };
  return {
    envPrefix: [],
    plugins: [react(), feedbackSessionGuard(apiPort, proxyKey), resourceIntegrity()],
    define: { __FEEDBACK_PROJECT_KEY__: JSON.stringify(projectKey), __BOILER_APP_VERSION__: JSON.stringify(version) },
    server: { proxy, headers, strictPort: true },
    preview: { proxy, headers: { ...headers, 'Content-Security-Policy': contentSecurityPolicy.replace("script-src 'self';", `script-src 'self' ${isPreview ? importMapCsp() : ''};`) }, strictPort: true },
    build: { cssCodeSplit: false, rollupOptions: { output: {
      onlyExplicitManualChunks: true,
      manualChunks(id) {
        if (id.endsWith('/three/build/three.core.js')) return 'three-core';
        if (id.endsWith('/three/build/three.module.js')) return 'three-webgl';
      },
    } } },
  };
});
