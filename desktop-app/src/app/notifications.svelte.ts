import { execute, isNative } from '../bridge/client';
import type { DeliveryPage } from '../bridge/contracts';
import { deliveryCounts, needsReview } from '../components/delivery';
import { deliveriesFor } from '../preview/fixtures';
import { app } from './state.svelte';

type Query = { days: number; event: string; category: string; offset: number; limit: number };

function previewPage({ days, event, category, offset, limit }: Query): DeliveryPage {
  const records = deliveriesFor(app.scenario);
  const scoped = records.filter(row => (!days || row.ageDays < days) && (event === 'all' || row.event === event));
  const matches = scoped.filter(row => category === 'all' || (category === 'review' ? needsReview(row) : row.state === category));
  return { deliveries: matches.slice(offset, offset + limit), counts: deliveryCounts(scoped),
    total: matches.length, available: records.length };
}

// Each mounted view owns its request. Switching a filter or leaving the view
// drops late pages and stops requesting further batches from the bridge.
export function notificationPage(filters: () => Query) {
  const query = $derived(filters());
  let result = $state.raw<DeliveryPage>();
  let loading = $state(false);
  let previous: Query | undefined;

  $effect(() => {
    const current = query;
    if (!isNative) {
      result = previewPage(current);
      return;
    }
    if (!app.loaded) { result = undefined; loading = false; return; }
    // Opening the window and explicit checks invalidate the current page.
    app.notificationRefresh;
    if (document.hidden) return;
    if (previous !== current) result = undefined;
    previous = current;
    let cancelled = false;
    loading = true;
    async function scan() {
      const params = { ...current, incremental: true };
      while (!cancelled && !document.hidden) {
        const { status, data } = await execute('list_notifications', params);
        if (cancelled) return;
        if (status !== 'confirmed' || !data) break;
        if (data.deliveries) result = { ...data, deliveries: data.deliveries };
        if (!data.loading) {
          if (!data.deliveries) result = undefined;
          return;
        }
      }
      if (!document.hidden) result = undefined;
    }
    void scan().catch(() => {
      if (!cancelled) result = undefined;
    }).finally(() => {
      if (!cancelled) loading = false;
    });
    return () => { cancelled = true; };
  });

  return {
    get rows() { return result?.deliveries ?? []; },
    get counts() { return result?.counts; },
    get total() { return result?.total ?? result?.deliveries.length ?? 0; },
    get empty() { return result?.available === 0; },
    get failed() { return !loading && !result && (app.loaded || !!app.error); },
    get loading() { return loading; },
    get reading() { return (!app.loaded && !app.error) || (loading && !result?.counts); },
    refresh() { app.notificationRefresh++; },
  };
}
