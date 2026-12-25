/** Real App and navigation with a closed, GET-only synthetic transport. */
import { createRoot } from 'react-dom/client';
import { flushSync } from 'react-dom';
import { App } from '../../src/App';
import '../../src/styles/index.css';
import '../../src/styles/workspace.css';
import '../../src/pages/Overview.css';
import '../../src/pages/Report.css';
import '../../src/styles/product-ui.css';
import '../../src/styles/workbench-light.css';
import '../../src/styles/workspace-nav.css';

const ledger: { method: string; path: string }[] = [];
const unknown: string[] = [];
const limits = { total_call_limit: null, max_requests_per_minute: 10, concurrent: 1, request_timeout_seconds: 120, max_question_chars: 8000, project_max_question_chars: 2000 };
window.fetch = async (input, init) => {
  const url = new URL(String(input), location.origin);
  const method = init?.method ?? 'GET';
  ledger.push({ method, path: url.pathname + url.search });
  if (url.origin === location.origin && method === 'GET') {
    if (['/api/v1/rules/obligations', '/api/v1/benchmarks/overview'].includes(url.pathname)) {
      return Response.json({ error: { code: 'synthetic_catalog_unavailable', message: 'SYNTHETIC_TEST_ONLY' } }, { status: 503 });
    }
    if (url.pathname === '/api/v1/scans') return Response.json({ schema_version: '1.0', items: [], next_cursor: null });
    if (url.pathname === '/api/v1/portfolio/overview') {
      return Response.json({
        schema_version: 'openguard-portfolio/1',
        summary: {
          total_projects: 0,
          total_scans_considered: 0,
          dedup_mode: 'latest_per_project',
          scans_limit_reached: false,
          readiness_counts: { ready: 0, review_required: 0, blocked: 0 },
          risk_tier_counts: { blocked: 0, high: 0, medium: 0, low: 0 },
          policy_pass_count: 0,
          policy_pass_rate: null,
          domain_totals: {
            components: 0, conflicts: 0, incompatible: 0, copyleft: 0,
            ai_assets: 0, ai_conflicts: 0, source_header_files: 0, source_header_conflicts: 0,
            container_manifests: 0, container_images: 0, container_unpinned: 0,
          },
        },
        license_distribution: [],
        top_risk_projects: [],
        hotspots: [],
        projects: [],
        limit: 25,
        offset: 0,
        filtered_total: 0,
        policy: { fail_on: [], triggered: [], exit_code: 0 },
      });
    }
    if (url.pathname === '/api/v1/assistant/conversations') return Response.json({ schema_version: 'openguard-assistant/1', items: [], limits, has_more: false, cursor: null });
    if (/^\/api\/v1\/scans\/SYNTHETIC_[a-z]+$/.test(url.pathname)) return Response.json({ error: { code: 'synthetic_missing_scan', message: 'SYNTHETIC_TEST_ONLY missing scan' } }, { status: 404 });
  }
  unknown.push(`${method} ${url.href}`);
  throw new Error('SYNTHETIC_UNKNOWN_REQUEST');
};
history.replaceState({}, '', '/app/new-scan?mode=api');
sessionStorage.removeItem('og-projecting');
flushSync(() => createRoot(document.getElementById('root')!).render(<App />));
(window as any).__WORKSPACE_NAV__ = {
  ready: true,
  classification: 'SYNTHETIC_TEST_ONLY_REAL_APP_CLOSED_GET_ONLY_TRANSPORT',
  ledger,
  unknown,
  jump(path: string) {
    history.pushState({}, '', path);
    dispatchEvent(new PopStateEvent('popstate'));
  },
};
