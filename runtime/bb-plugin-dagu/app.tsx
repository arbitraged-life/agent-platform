import { useEffect, useRef, useState } from 'react';
import { definePluginApp, useBbNavigate, useSettings, UrlLink } from '@get-bb/plugin-sdk/app';
import { localDaguUrl } from './connection.mjs';
import './app.css';

function DaguPage() {
  const { values, isLoading } = useSettings();
  const navigate = useBbNavigate();
  const opened = useRef<string | null>(null);
  const [declined, setDeclined] = useState(false);
  let url: string | null = null;
  let error: string | null = null;
  if (!isLoading) {
    try {
      url = localDaguUrl(values?.port);
    } catch (cause) {
      error = cause instanceof Error ? cause.message : 'Invalid local port.';
    }
  }

  useEffect(() => {
    if (url !== null && opened.current !== url) {
      opened.current = url;
      setDeclined(!navigate.openUrl(url));
    }
  }, [url, navigate]);

  return (
    <div className="dagu-page">
      <div className="dagu-content">
        <p className="dagu-eyebrow">LOCAL AUTOMATIONS</p>
        <h2>The native Dagu workspace</h2>
        <p>
          Workflows, schedules, execution history, and logs stay in Dagu.
          This page opens its existing UI; it does not create jobs or run a scheduler.
        </p>
        {isLoading ? <p role="status">Loading connection…</p> : null}
        {error ? <p role="alert">{error} Set the local web port in this plugin’s settings.</p> : null}
        {url ? (
          <>
            <div className="dagu-actions">
              <button className="dagu-primary" onClick={() => setDeclined(!navigate.openUrl(url))}>
                Open Dagu
              </button>
              <UrlLink href={`${url}dags`}>Workflows</UrlLink>
              <UrlLink href={`${url}dag-runs`}>Executions &amp; logs</UrlLink>
            </div>
            <p className="dagu-address"><a href={url} target="_blank" rel="noopener noreferrer">{url}</a></p>
          </>
        ) : null}
        {declined ? <p role="alert">BB could not handle this URL. Use the address link above.</p> : null}
        <div className="dagu-note">
          <h3>One scheduler, two workspaces</h3>
          <p>Dagu owns host jobs and fixed pipelines. BB Automations owns project scripts and scheduled agent threads.</p>
          <p>
            Use BB Desktop’s in-app Browser to keep Dagu beside this page.
            Dagu blocks iframe embedding, so its security headers remain unchanged.
            The address points to the computer running your browser—not a remote BB server.
          </p>
          <p>If the page cannot connect, check the local Dagu web service. Closing BB does not stop Dagu.</p>
        </div>
      </div>
    </div>
  );
}

export default definePluginApp((app) => {
  app.slots.navPanel({
    id: 'automations',
    path: 'automations',
    title: 'Dagu',
    icon: 'Workflow',
    component: DaguPage,
  });
});
