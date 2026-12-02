import { useEffect, useState } from 'react';
import {
  InlineNotification,
  SkeletonText,
  Table,
  TableBody,
  TableCell,
  TableExpandHeader,
  TableExpandRow,
  TableExpandedRow,
  TableHead,
  TableHeader,
  TableRow,
  Tag,
} from '@carbon/react';

const seconds = (ms) => (ms == null ? '-' : `${(ms / 1000).toFixed(1)} s`);

function CountsTable({ title, periodLabel, rows, periodKey }) {
  return (
    <section className="feedback-section">
      <h4>{title}</h4>
      {rows.length === 0 ? (
        <p className="chat-muted">Nothing recorded yet.</p>
      ) : (
        <Table size="md" useZebraStyles>
          <TableHead>
            <TableRow>
              <TableHeader>{periodLabel}</TableHeader>
              <TableHeader>Questions asked</TableHeader>
              <TableHeader>Answered</TableHeader>
              <TableHeader>Clarifications</TableHeader>
              <TableHeader>Errors</TableHeader>
              <TableHeader>Average answer time</TableHeader>
              <TableHeader>Thumbs up</TableHeader>
              <TableHeader>Thumbs down</TableHeader>
            </TableRow>
          </TableHead>
          <TableBody>
            {[...rows].reverse().map((r) => (
              <TableRow key={r[periodKey]}>
                <TableCell>{r[periodKey]}</TableCell>
                <TableCell>{r.asked}</TableCell>
                <TableCell>{r.answered}</TableCell>
                <TableCell>{r.clarifications}</TableCell>
                <TableCell>{r.errors}</TableCell>
                <TableCell>{seconds(r.avg_answer_ms)}</TableCell>
                <TableCell>{r.positive}</TableCell>
                <TableCell>{r.negative}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </section>
  );
}

function FeedbackTable({ items }) {
  const [open, setOpen] = useState(() => new Set());
  const toggle = (id) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <section className="feedback-section">
      <h4>Thumbs-down feedback (newest first)</h4>
      {items.length === 0 ? (
        <p className="chat-muted">No thumbs-down yet.</p>
      ) : (
        <Table size="md">
          <TableHead>
            <TableRow>
              <TableExpandHeader />
              <TableHeader>When</TableHeader>
              <TableHeader>Question</TableHeader>
              <TableHeader>Reason</TableHeader>
              <TableHeader>Comment</TableHeader>
              <TableHeader>How it was answered</TableHeader>
            </TableRow>
          </TableHead>
          <TableBody>
            {items.flatMap((f) => {
              const isOpen = open.has(f.id);
              return [
                <TableExpandRow
                  key={f.id}
                  ariaLabel="Show the answer"
                  isExpanded={isOpen}
                  onExpand={() => toggle(f.id)}
                >
                  <TableCell>{new Date(f.ts).toLocaleString()}</TableCell>
                  <TableCell>{f.question || '-'}</TableCell>
                  <TableCell>
                    {(f.categories || []).map((c) => (
                      <Tag key={c} type="red" size="sm">{c}</Tag>
                    ))}
                  </TableCell>
                  <TableCell>{f.text || '-'}</TableCell>
                  <TableCell>{f.method || '-'}</TableCell>
                </TableExpandRow>,
                isOpen && (
                  <TableExpandedRow key={`${f.id}-answer`} colSpan={6}>
                    <p className="chat-muted">The answer that was shown:</p>
                    <pre className="chat-pre">{f.answer || '(not recorded)'}</pre>
                  </TableExpandedRow>
                ),
              ];
            })}
          </TableBody>
        </Table>
      )}
    </section>
  );
}

/** Usage counts by month and day, and the thumbs-down feedback with the answer that was shown. */
export default function FeedbackPage() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    const controller = new AbortController();
    const get = (url) =>
      fetch(url, { signal: controller.signal }).then((r) =>
        r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`)),
      );
    Promise.all([get('/api/metrics?days=31'), get('/api/feedback?negative=1&limit=100')])
      .then(([metrics, feedback]) => setData({ metrics, feedback: feedback.feedback || [] }))
      .catch((e) => {
        if (e.name !== 'AbortError') setError(e.message);
      });
    return () => controller.abort();
  }, []);

  if (error) {
    return (
      <InlineNotification
        kind="error"
        title="Could not load usage and feedback."
        subtitle={error}
        hideCloseButton
      />
    );
  }
  if (!data) return <SkeletonText paragraph lineCount={6} />;
  return (
    <>
      <p className="sources-intro">
        Counts only: questions are not stored. A thumbs-down keeps the question, the answer shown and your comment.
      </p>
      <CountsTable title="By month" periodLabel="Month" rows={data.metrics.monthly} periodKey="month" />
      <CountsTable title="By day (last 31 days)" periodLabel="Day" rows={data.metrics.daily} periodKey="day" />
      <FeedbackTable items={data.feedback} />
    </>
  );
}
