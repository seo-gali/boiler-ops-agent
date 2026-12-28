import { useEffect, useRef, useState } from 'react';
import { apiFetch, useSession } from './session';
import { integrity, path } from './feedback-widget.integrity.json';

type Controller = { destroy(): void; updateContext(value: { screenId: string; appVersion: string }): void };
type Initialize = (options: { apiBaseUrl: string; projectKey: string; getToken(): Promise<string>; screenId: string; appVersion: string }) => Controller;
declare global {
  interface Window { FeedbackHub?: { initFeedbackWidget: Initialize } }
  const __FEEDBACK_PROJECT_KEY__: string;
  const __BOILER_APP_VERSION__: string;
}
let loading: Promise<void> | null = null;
function loadSdk() {
  if (loading) return loading;
  loading = new Promise<void>((resolve, reject) => {
    const script = document.createElement('script');
    script.src = path; script.integrity = integrity; script.crossOrigin = 'anonymous'; script.dataset.feedbackSdk = 'true';
    script.onload = () => { if (window.FeedbackHub) resolve(); else { script.remove(); loading = null; reject(new Error('SDK 초기화 실패')); } };
    script.onerror = () => { script.remove(); loading = null; reject(new Error('SDK 무결성·연결 확인 필요')); };
    document.head.append(script);
  });
  return loading;
}

export function FeedbackWidget({ screenId }: { screenId: string }) {
  const { user } = useSession(), controller = useRef<Controller | null>(null), currentScreen = useRef(screenId);
  const [error, setError] = useState(false), [retry, setRetry] = useState(0);
  currentScreen.current = screenId;
  useEffect(() => {
    let active = true; setError(false);
    void loadSdk().then(() => {
      if (!active) return;
      controller.current = window.FeedbackHub!.initFeedbackWidget({ apiBaseUrl: '/feedback-api/v1', projectKey: __FEEDBACK_PROJECT_KEY__,
        screenId: currentScreen.current, appVersion: __BOILER_APP_VERSION__, getToken: async () => {
          const response = await apiFetch('/api/feedback-token', { cache: 'no-store', referrerPolicy: 'no-referrer' });
          if (!response.ok) throw new Error('피드백 인증 실패');
          const data = await response.json();
          if (typeof data.token !== 'string' || data.token.length > 8192 || data.project_key !== __FEEDBACK_PROJECT_KEY__) throw new Error('피드백 인증 응답 확인 필요');
          return data.token;
        } });
      const root = document.querySelector('feedback-hub-root')?.shadowRoot;
      root?.querySelector<HTMLElement>('.launcher')?.style.setProperty('bottom', '96px');
      const panel = root?.querySelector<HTMLElement>('.panel');
      if (panel) { panel.style.bottom = '154px'; panel.style.maxHeight = 'calc(100dvh - 180px)'; panel.style.width = 'min(420px, calc(100% - 24px))'; }
    }).catch(() => { if (active) setError(true); });
    return () => { active = false; controller.current?.destroy(); controller.current = null; };
  }, [user.user_id, retry]);
  useEffect(() => { controller.current?.updateContext({ screenId, appVersion: __BOILER_APP_VERSION__ }); }, [screenId]);
  return error ? <p className="feedback-widget-notice" role="status">피드백 도구를 불러오지 못했습니다. <button type="button" onClick={() => setRetry((value) => value + 1)}>다시 시도</button></p> : null;
}
