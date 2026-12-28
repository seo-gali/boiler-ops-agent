import type { Plugin, ViteDevServer } from 'vite';

type FeedbackRequest = {
  url?: string;
  headers: Record<string, string | string[] | undefined>;
  socket: { remoteAddress?: string };
};

export function feedbackSessionGuard(apiPort: number, proxyKey?: string): Plugin {
  const install = (server: { middlewares: ViteDevServer['middlewares'] }) => {
    server.middlewares.use(async (incoming, response, next) => {
      const request = incoming as typeof incoming & FeedbackRequest;
      if (!/^\/feedback-api\/v1(?:\/|$)/.test(request.url ?? '')) return next();
      const reject = (status: number) => {
        if (response.writableEnded || response.destroyed) return;
        response.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
        response.end(JSON.stringify({ error: { code: 'HOST_SESSION_REQUIRED', message: status === 401 ? '호스트에 다시 로그인해 주세요.' : '호스트 인증 연결을 확인해 주세요.' } }));
      };
      const authorization = request.headers.authorization;
      if (typeof authorization !== 'string' || !authorization || authorization.length > 8192) return reject(401);
      let upstream: Response;
      try {
        upstream = await fetch('http://127.0.0.1:' + apiPort + '/api/feedback-session', {
          headers: { Authorization: authorization }, signal: AbortSignal.timeout(5000), redirect: 'error'
        });
        await upstream.body?.cancel();
      } catch { return reject(503); }
      if (upstream.status !== 204) return reject(upstream.status === 401 ? 401 : 503);
      delete request.headers.cookie;
      delete request.headers['x-feedback-client-ip'];
      delete request.headers['x-feedback-proxy-key'];
      const peer = request.socket.remoteAddress;
      if (proxyKey && peer) {
        request.headers['x-feedback-client-ip'] = peer.replace(/^::ffff:(?=\d+\.)/i, '');
        request.headers['x-feedback-proxy-key'] = proxyKey;
      }
      if (!response.destroyed && !response.writableEnded) next();
    });
  };
  return { name: 'feedback-host-session', configureServer: install, configurePreviewServer: install };
}
