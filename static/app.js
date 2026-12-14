/* NoPeek Frontend Application */

const state = {
  config: { base_url: window.location.origin, mcp_url: `${window.location.origin}/mcp` },
  rooms: [],
  activeRoom: null,
  activeView: 'home', // 'home' | 'organizer' | 'vendor'
  ownerToken: null,
  vendorToken: null,
  vendorPortal: null,
  mcpCheckResult: null,
  countdownTimer: null,
  typewriterTimer: null,
  draftForm: null,
};

function escapeHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function showToast(message, type = 'info') {
  const container = document.getElementById('toast-container');
  const colors = {
    info: 'bg-[#1f2937] text-white border-slate-700',
    success: 'bg-[#10b981] text-white border-emerald-500',
    error: 'bg-[#e11d48] text-white border-rose-500',
    warning: 'bg-amber-600 text-white border-amber-500',
  };
  const el = document.createElement('div');
  el.className = `pointer-events-auto px-4 py-3 rounded-[4px] shadow-lg border text-xs font-ui font-semibold ${colors[type] || colors.info}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const err = new Error(
      typeof data?.detail === 'string'
        ? data.detail
        : data?.detail?.message || `HTTP ${res.status}`
    );
    err.status = res.status;
    err.payload = data;
    throw err;
  }
  return data;
}

function formatMoney(currency, amount) {
  if (amount === null || amount === undefined) return '—';
  const num = Number(amount);
  const locale = currency === 'INR' ? 'en-IN' : 'en-US';
  return `${currency} ${num.toLocaleString(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function formatDateTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function formatCountdown(seconds) {
  if (seconds <= 0) return '0s';
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  if (d > 0) return `${d}d ${h}h ${m}m ${s}s`;
  if (h > 0) return `${h}h ${m}m ${s}s`;
  return `${m}m ${s}s`;
}

function copyText(text, label = 'Copied') {
  navigator.clipboard.writeText(text).then(
    () => showToast(`${label} copied to clipboard`, 'success'),
    () => showToast('Copy failed; please copy manually', 'warning')
  );
}

async function sha256HexBrowser(text) {
  const encoder = new TextEncoder();
  const buf = await crypto.subtle.digest('SHA-256', encoder.encode(text));
  return Array.from(new Uint8Array(buf))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('');
}

function parseHashRoute() {
  const hash = window.location.hash.replace(/^#/, '');
  const sectionAnchors = new Set(['workflow', 'confidence', 'security', 'compare', 'rooms']);
  if (!hash || hash === 'home' || sectionAnchors.has(hash)) {
    return { view: 'home', anchor: sectionAnchors.has(hash) ? hash : null };
  }
  const params = new URLSearchParams(hash);
  const roomId = params.get('room');
  const vendor = params.get('vendor');
  const owner = params.get('owner');
  if (roomId && vendor) {
    return { view: 'vendor', roomId, vendorToken: vendor };
  }
  if (roomId) {
    return { view: 'organizer', roomId, ownerToken: owner };
  }
  return { view: 'home' };
}

function navigateToHash(hash) {
  window.location.hash = hash;
}

async function syncFromHash() {
  clearCountdown();
  clearTypewriter();
  const route = parseHashRoute();
  state.mcpCheckResult = null;

  if (route.view === 'home') {
    state.activeView = 'home';
    state.activeRoom = null;
    state.vendorPortal = null;
    await loadRooms();
    render();
    if (route.anchor) {
      document.getElementById(route.anchor)?.scrollIntoView({ behavior: 'smooth' });
    }
    return;
  }

  if (route.view === 'vendor') {
    state.activeView = 'vendor';
    state.vendorToken = route.vendorToken;
    try {
      const [room, portal] = await Promise.all([
        api(`/api/rooms/${encodeURIComponent(route.roomId)}`),
        api(`/api/rooms/${encodeURIComponent(route.roomId)}/vendor/${encodeURIComponent(route.vendorToken)}`),
      ]);
      state.activeRoom = room;
      state.vendorPortal = portal;
      startCountdownIfSealed();
      render();
      window.scrollTo({ top: 0, behavior: 'instant' });
    } catch (err) {
      showToast(err.message, 'error');
      navigateToHash('home');
    }
    return;
  }

  if (route.view === 'organizer') {
    state.activeView = 'organizer';
    state.ownerToken = route.ownerToken || null;
    state.vendorToken = null;
    state.vendorPortal = null;
    try {
      const room = await api(`/api/rooms/${encodeURIComponent(route.roomId)}`);
      state.activeRoom = room;
      if (room.status === 'draft') {
        initDraftFormFromRoom(room);
      }
      startCountdownIfSealed();
      render();
      window.scrollTo({ top: 0, behavior: 'instant' });
    } catch (err) {
      showToast(err.message, 'error');
      navigateToHash('home');
    }
  }
}

function initDraftFormFromRoom(room) {
  const hoursLeft = Math.max(1, Math.round((new Date(room.unlock_at).getTime() - Date.now()) / 3600000));
  state.draftForm = {
    title: room.title,
    description: room.description,
    currency: room.currency,
    unlock_hours: hoursLeft,
    line_items: room.line_items.map((li) => ({ ...li })),
    vendor_names: room.vendor_slots.map((v) => v.vendor_name),
  };
}

function clearCountdown() {
  if (state.countdownTimer) {
    clearInterval(state.countdownTimer);
    state.countdownTimer = null;
  }
}

function clearTypewriter() {
  if (state.typewriterTimer) {
    clearTimeout(state.typewriterTimer);
    state.typewriterTimer = null;
  }
}

function startHeroTypewriter() {
  clearTypewriter();
  const el = document.getElementById('hero-typewriter');
  if (!el) return;

  const phrases = [
    'sealed bidding.',
    'fair comparisons.',
    'zero price leaks.',
    'impartial awards.',
  ];
  let phraseIdx = 0;
  let charIdx = 0;
  let deleting = false;

  const tick = () => {
    const target = document.getElementById('hero-typewriter');
    if (!target) return;
    const current = phrases[phraseIdx];

    if (!deleting) {
      charIdx += 1;
      target.textContent = current.slice(0, charIdx);
      if (charIdx >= current.length) {
        deleting = true;
        state.typewriterTimer = setTimeout(tick, 1650);
        return;
      }
      state.typewriterTimer = setTimeout(tick, 62);
      return;
    }

    charIdx -= 1;
    target.textContent = current.slice(0, charIdx);
    if (charIdx <= 0) {
      deleting = false;
      phraseIdx = (phraseIdx + 1) % phrases.length;
      state.typewriterTimer = setTimeout(tick, 320);
      return;
    }
    state.typewriterTimer = setTimeout(tick, 36);
  };

  el.textContent = '';
  state.typewriterTimer = setTimeout(tick, 220);
}

function startCountdownIfSealed() {
  clearCountdown();
  if (!state.activeRoom || state.activeRoom.status !== 'sealed' || state.activeRoom.is_unlocked) return;
  let remaining = state.activeRoom.remaining_seconds;
  state.countdownTimer = setInterval(() => {
    remaining = Math.max(0, remaining - 1);
    const el = document.getElementById('live-countdown');
    if (el) el.textContent = formatCountdown(remaining);
    if (remaining === 0) {
      clearCountdown();
      syncFromHash();
    }
  }, 1000);
}

async function loadConfig() {
  try {
    state.config = await api('/api/config');
    const urlEl = document.getElementById('mcp-url-display');
    if (urlEl) urlEl.textContent = state.config.mcp_url;
  } catch {
    // keep origin fallback
  }
}

async function loadRooms() {
  try {
    state.rooms = await api('/api/rooms');
  } catch (err) {
    showToast(`Could not load rooms: ${err.message}`, 'error');
  }
}

async function seedAndOpenDemo() {
  try {
    const room = await api('/api/demo/seed', { method: 'POST' });
    showToast('Demo quote room opened', 'success');
    navigateToHash(`room=${room.id}&owner=${room.owner_token}`);
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function createQuickBlankDraft() {
  try {
    const room = await api('/api/rooms', {
      method: 'POST',
      body: JSON.stringify({
        title: 'Office Laptop & Monitor Procurement',
        description: 'Standardized 3-quote request for engineering hardware.',
        currency: 'INR',
        unlock_hours_from_now: 24,
        line_items: [
          { name: '14-inch Developer Laptop (32GB RAM, 1TB SSD)', unit: 'unit', quantity: 5, is_mandatory: true },
          { name: '27-inch 4K USB-C Monitor', unit: 'unit', quantity: 5, is_mandatory: true },
          { name: '3-Year On-Site Warranty Upgrade', unit: 'pack', quantity: 5, is_mandatory: false },
        ],
        vendor_names: ['TechSource India', 'Apex IT Supplies', 'CloudEdge Hardware'],
      }),
    });
    showToast('Draft room created', 'success');
    navigateToHash(`room=${room.id}&owner=${room.owner_token}`);
  } catch (err) {
    showToast(err.message, 'error');
  }
}

function statusBadge(status) {
  const styles = {
    draft: 'bg-[#f7f8fb] text-[#535d70] border-[#e4e8f0]',
    sealed: 'bg-brand-soft text-brand border-brand-tint',
    revealed: 'bg-emerald-50 text-[#047857] border-emerald-200',
    awarded: 'bg-[#4b4efc] text-white border-[#4b4efc]',
  };
  const labels = {
    draft: 'Draft',
    sealed: 'Sealed',
    revealed: 'Unlocked',
    awarded: 'Awarded',
  };
  return `<span class="inline-flex items-center px-2.5 py-0.5 rounded-[4px] text-xs font-ui font-semibold border ${styles[status] || styles.draft}">${labels[status] || escapeHtml(status)}</span>`;
}

function render() {
  const root = document.getElementById('app-root');
  if (state.activeView === 'home') {
    root.innerHTML = renderHome();
    bindHomeEvents();
    startHeroTypewriter();
    return;
  }
  clearTypewriter();
  root.innerHTML = `<div class="max-w-[1280px] mx-auto px-5 sm:px-8 py-8">${renderRoomShell()}</div>`;
  bindRoomEvents();
}

function renderHome() {
  const roomsHtml = state.rooms.length
    ? state.rooms
        .map(
          (r) => `
          <div class="bg-white rounded-lg border border-brand-line p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4 hover:border-brand/50 transition">
            <div>
              <div class="flex flex-wrap items-center gap-2.5">
                ${statusBadge(r.status)}
                <span class="mono text-xs text-brand-muted">${escapeHtml(r.id)}</span>
              </div>
              <h3 class="font-bold text-lg text-brand-ink mt-2">${escapeHtml(r.title)}</h3>
              <p class="text-xs text-brand-body mt-1">
                ${r.submitted_count} of ${r.total_vendors} quotes deposited &bull; Unlocks ${formatDateTime(r.unlock_at)} &bull; Created ${formatDateTime(r.created_at)}
              </p>
            </div>
            <button data-open-room="${escapeHtml(r.id)}" type="button" class="btn-primary shrink-0 px-5 py-2.5 text-xs cursor-pointer">
              Open Room
            </button>
          </div>`
        )
        .join('')
    : `<div class="bg-white rounded-lg border border-dashed border-[#d7d7d7] p-8 text-center">
         <p class="text-sm font-semibold text-brand-ink">No quote rooms yet</p>
         <p class="text-xs text-brand-muted mt-1">Launch the interactive demo or connect Claude to create your first room.</p>
       </div>`;

  const audiences = [
    'Apartment Committees',
    'Startup Operations',
    'Interior Studios',
    'Facility Managers',
    'Construction Teams',
    'Event Agencies',
    'SME Procurement',
    'Homeowners',
  ];
  const marqueeItems = [...audiences, ...audiences]
    .map(
      (label) =>
        `<span class="mx-7 text-sm font-semibold text-brand-muted tracking-tight shrink-0">${escapeHtml(label)}</span>`
    )
    .join('');

  return `
    <!-- 1. Hero Section (Volopay Pattern: 50/50 Split + Animated #4b4efc Typewriter + Laptop Dashboard Preview) -->
    <section class="bg-white pt-12 pb-12 sm:pt-16 sm:pb-14">
      <div class="max-w-[1280px] mx-auto px-5 grid grid-cols-1 lg:grid-cols-12 gap-10 items-center">
        <div class="lg:col-span-6">
          <h1 class="text-[36px] sm:text-[56px] font-bold tracking-[-0.025em] text-brand-ink leading-[1.16]">
            Vendor Quote Vault Made Easy for
            <span class="block min-h-[1.22em] mt-1">
              <span id="hero-typewriter" class="text-brand">sealed bids.</span><span class="typewriter-caret" aria-hidden="true">|</span>
            </span>
          </h1>
          <p class="mt-5 text-base sm:text-[20px] text-brand-muted leading-[1.6] max-w-xl">
            Draft standardized quote rooms from Claude, lock the line items, and keep every vendor price sealed until the closing deadline.
          </p>

          <div class="mt-8 flex flex-wrap items-center gap-3.5">
            <button id="btn-home-demo" type="button" class="btn-primary px-7 py-3 text-[15px] cursor-pointer">
              Launch Live Demo
            </button>
            <button id="btn-home-draft" type="button" class="btn-outline-gray px-6 py-3 text-[15px] cursor-pointer">
              Create Quote Room
            </button>
          </div>
        </div>

        <!-- Laptop Frame Dashboard Preview (Matches Volopay Hero Laptop Motif) -->
        <div class="lg:col-span-6">
          <div class="mx-auto max-w-[580px]">
            <div class="rounded-t-[18px] bg-[#18181b] p-2.5 sm:p-3.5 shadow-mega border border-slate-800">
              <div class="w-1.5 h-1.5 rounded-full bg-slate-600 mx-auto mb-2"></div>
              <div class="rounded-md bg-white overflow-hidden border border-slate-200">
                <div class="px-5 py-3.5 border-b border-brand-line flex items-center justify-between bg-[#faf9fa]">
                  <div>
                    <div class="font-bold text-sm text-brand-ink">Hostel Exterior Waterproofing</div>
                    <div class="text-[11px] text-brand-muted mt-0.5">4 line items &bull; Closes Friday, 5:00 PM</div>
                  </div>
                  <span class="px-2.5 py-0.5 rounded-[4px] bg-brand-soft text-brand text-[11px] font-ui font-bold">Sealed</span>
                </div>
                <div class="divide-y divide-brand-line text-xs">
                  <div class="px-5 py-3 flex items-center justify-between bg-white">
                    <div>
                      <div class="font-semibold text-brand-ink">Apex Coatings</div>
                      <div class="mono text-[10px] text-brand-muted">Receipt #8f3a91c2</div>
                    </div>
                    <span class="text-brand-body font-medium">Locked until 5:00 PM</span>
                  </div>
                  <div class="px-5 py-3 flex items-center justify-between bg-brand-zebra">
                    <div>
                      <div class="font-semibold text-brand-ink">Metro Painters</div>
                      <div class="mono text-[10px] text-brand-muted">Receipt #4c90e17b</div>
                    </div>
                    <span class="text-brand-body font-medium">Locked until 5:00 PM</span>
                  </div>
                  <div class="px-5 py-3 flex items-center justify-between bg-white">
                    <div>
                      <div class="font-semibold text-brand-ink">Kaveri Civil Works</div>
                      <div class="text-[10px] text-brand-muted">Private link active</div>
                    </div>
                    <span class="text-brand-muted">Awaiting quote</span>
                  </div>
                </div>
                <div class="px-5 py-2.5 bg-[#f3f6f8] border-t border-brand-line flex items-center justify-between text-[11px] text-brand-body">
                  <span>All totals remain unreadable before closing</span>
                  <span class="font-ui font-semibold text-brand">2 / 3 deposited</span>
                </div>
              </div>
            </div>
            <div class="h-3 bg-gradient-to-b from-[#d1d5db] to-[#9ca3af] rounded-b-xl mx-2 shadow-sm"></div>
          </div>
        </div>
      </div>

      <!-- Edge-Faded Marquee Strip -->
      <div class="max-w-[1280px] mx-auto px-5 mt-14 pt-6 border-t border-brand-line/60">
        <div class="marquee-mask overflow-hidden py-1">
          <div class="marquee-track items-center">${marqueeItems}</div>
        </div>
      </div>
    </section>

    <!-- 2. Volopay 50/50 Alternating Product Splits (Sections 4 & 5 Style) -->
    <section id="workflow" class="bg-white py-12">
      <div class="max-w-[1280px] mx-auto px-5 space-y-16">
        <!-- Split A: Text Left / Product Frame Right -->
        <div class="grid grid-cols-1 md:grid-cols-12 gap-10 items-center">
          <div class="md:col-span-6 md:pr-5">
            <h2 class="text-3xl sm:text-[48px] font-bold text-brand-ink leading-[1.22] tracking-tight mb-5">
              Standardize quotes before anyone bids
            </h2>
            <p class="text-[18px] sm:text-[20px] text-brand-muted leading-[1.6]">
              Send messy project notes from Claude into a structured line-item table. Edit quantities, mark mandatory scope items, and freeze the checklist before inviting vendors.
            </p>
          </div>
          <div class="md:col-span-6 md:pl-5">
            <div class="rounded-lg bg-brand-band p-6 sm:p-8">
              <div class="bg-white rounded-lg border border-brand-line shadow-frame p-5">
                <div class="flex items-center justify-between pb-3 border-b border-brand-line">
                  <span class="text-sm font-bold text-brand-ink">Scope Checklist</span>
                  <span class="text-xs font-ui font-semibold text-brand">Editable Draft</span>
                </div>
                <div class="mt-3 space-y-2.5 text-xs">
                  <div class="flex items-center justify-between p-2.5 rounded bg-brand-zebra">
                    <span class="font-semibold text-brand-ink">Wall crack filling &amp; prep</span>
                    <span class="text-brand-muted">4,500 sq ft &bull; Mandatory</span>
                  </div>
                  <div class="flex items-center justify-between p-2.5 rounded bg-white border border-brand-line/70">
                    <span class="font-semibold text-brand-ink">Waterproofing primer coat</span>
                    <span class="text-brand-muted">4,500 sq ft &bull; Mandatory</span>
                  </div>
                  <div class="flex items-center justify-between p-2.5 rounded bg-brand-zebra">
                    <span class="font-semibold text-brand-ink">Safety scaffolding setup</span>
                    <span class="text-brand-muted">1 lump sum &bull; Mandatory</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- Split B: Product Frame Left / Text Right -->
        <div class="grid grid-cols-1 md:grid-cols-12 gap-10 items-center">
          <div class="md:col-span-6 md:pr-5 order-2 md:order-1">
            <div class="rounded-lg bg-brand-band p-6 sm:p-8">
              <div class="bg-white rounded-lg border border-brand-line shadow-frame p-5">
                <div class="flex items-center justify-between pb-3 border-b border-brand-line">
                  <span class="text-sm font-bold text-brand-ink">Simultaneous Reveal</span>
                  <span class="text-xs font-ui font-semibold text-[#047857]">Unlocked</span>
                </div>
                <div class="mt-3 space-y-2.5 text-xs">
                  <div class="flex items-center justify-between p-3 rounded border border-[#10b981] bg-white">
                    <div>
                      <div class="font-bold text-brand-ink">Apex Coatings</div>
                      <div class="text-[11px] text-[#047857]">All mandatory items included</div>
                    </div>
                    <div class="mono font-bold text-brand-ink">INR 1,84,500</div>
                  </div>
                  <div class="flex items-center justify-between p-3 rounded border border-rose-200 bg-rose-50/40">
                    <div>
                      <div class="font-bold text-brand-ink">Metro Painters</div>
                      <div class="text-[11px] text-[#e11d48]">Excluded: Safety scaffolding</div>
                    </div>
                    <div class="mono font-bold text-brand-ink">INR 1,62,000</div>
                  </div>
                </div>
              </div>
            </div>
          </div>
          <div class="md:col-span-6 md:pl-5 order-1 md:order-2">
            <h2 class="text-3xl sm:text-[48px] font-bold text-brand-ink leading-[1.22] tracking-tight mb-5">
              Catch hidden exclusions the moment quotes open
            </h2>
            <p class="text-[18px] sm:text-[20px] text-brand-muted leading-[1.6]">
              All sealed envelopes open together at the deadline. NoPeek computes exact unit totals and surfaces skipped mandatory items immediately so a misleading low headline never slips through.
            </p>
          </div>
        </div>
      </div>
    </section>

    <!-- 3. Volopay "Business with confidence" Pattern (#f7f7f7, py-[75px], 48px H2, 474px max-w columns, #9b9dfd solid icons, 32px H3) -->
    <section id="confidence" class="bg-brand-band py-[75px] mt-10">
      <div class="max-w-[1280px] mx-auto px-5">
        <h2 class="text-3xl sm:text-[48px] font-semibold text-brand-ink leading-[1.25] mb-16">
          Quote with confidence
        </h2>

        <div class="flex flex-wrap justify-between gap-y-10">
          <div class="w-full md:w-[474px]">
            <svg class="w-6 h-6 text-brand-periwinkle" fill="currentColor" viewBox="0 0 24 24">
              <path d="M12 1L3 5v6c0 5.55 3.84 10.74 9 12 5.16-1.26 9-6.45 9-12V5l-9-4zm-1 14l-3.5-3.5 1.41-1.41L11 12.17l4.59-4.58L17 9l-6 6z" />
            </svg>
            <h3 class="text-[26px] sm:text-[32px] font-semibold text-brand-ink leading-[1.25] mt-4 mb-5">
              Time-locked quote vaults
            </h3>
            <p class="text-[18px] text-brand-muted leading-[1.6]">
              Every submitted vendor price remains sealed on the server until the closing timestamp. Neither team members nor connected AI tools can inspect figures early.
            </p>
          </div>

          <div class="w-full md:w-[474px]">
            <svg class="w-6 h-6 text-brand-periwinkle" fill="currentColor" viewBox="0 0 24 24">
              <path d="M18 8h-1V6c0-2.76-2.24-5-5-5S7 3.24 7 6v2H6c-1.1 0-2 .9-2 2v10c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V10c0-1.1-.9-2-2-2zm-6 9c-1.1 0-2-.9-2-2s.9-2 2-2 2 .9 2 2-.9 2-2 2zm3.1-9H8.9V6c0-1.71 1.39-3.1 3.1-3.1s3.1 1.39 3.1 3.1v2z" />
            </svg>
            <h3 class="text-[26px] sm:text-[32px] font-semibold text-brand-ink leading-[1.25] mt-4 mb-5">
              Trust and fairness
            </h3>
            <p class="text-[18px] text-brand-muted leading-[1.6]">
              Line items freeze permanently once the room opens for bidding. Every contractor prices the exact same checklist through their own private link without creating an account.
            </p>
          </div>

          <div class="w-full md:w-[474px] mt-4">
            <svg class="w-6 h-6 text-brand-periwinkle" fill="currentColor" viewBox="0 0 24 24">
              <path d="M12 12c2.21 0 4-1.79 4-4s-1.79-4-4-4-4 1.79-4 4 1.79 4 4 4zm0 2c-2.67 0-8 1.34-8 4v2h16v-2c0-2.66-5.33-4-8-4z" />
            </svg>
            <h3 class="text-[26px] sm:text-[32px] font-semibold text-brand-ink leading-[1.25] mt-4 mb-5">
              Tamper-evident vendor receipts
            </h3>
            <p class="text-[18px] text-brand-muted leading-[1.6]">
              When a bidder deposits a quote, they receive an immediate SHA-256 commitment receipt. After unlock, anyone can verify in the browser that no price was altered.
            </p>
          </div>

          <div class="w-full md:w-[474px] mt-4">
            <svg class="w-6 h-6 text-brand-periwinkle" fill="currentColor" viewBox="0 0 24 24">
              <path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z" />
            </svg>
            <h3 class="text-[26px] sm:text-[32px] font-semibold text-brand-ink leading-[1.25] mt-4 mb-5">
              Accountable award records
            </h3>
            <p class="text-[18px] text-brand-muted leading-[1.6]">
              Every blocked peek, quote deposit, and award decision writes to an append-only timeline. Selecting a costlier bid requires a written justification stored with the record.
            </p>
          </div>
        </div>
      </div>
    </section>

    <!-- 4. Volopay Dark 3x2 Stack (#1f2937, py-36, 367px max-w cards with bg-black/20) -->
    <section id="security" class="bg-brand-dark text-white py-24 sm:py-32">
      <div class="max-w-[1280px] mx-auto px-5">
        <h2 class="text-3xl sm:text-[48px] font-bold leading-[1.25] tracking-tight mb-4 max-w-2xl">
          Enforced by the server, not goodwill
        </h2>
        <p class="text-[18px] sm:text-[20px] text-brand-muted max-w-2xl mb-14">
          Controls built to stop quiet leaks, side deals, and skewed vendor comparisons.
        </p>

        <div class="flex flex-wrap justify-between gap-y-8">
          <div class="w-full md:w-[367px] rounded-lg p-8 pb-10 bg-black/20">
            <svg class="w-6 h-6 text-white" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
            <h3 class="text-[20px] font-semibold text-white mt-5 mb-2.5">Deadline locks</h3>
            <p class="text-sm text-brand-muted leading-relaxed">Requests to view quotes before closing time fail with a 403 refusal—including calls from Claude.</p>
          </div>

          <div class="w-full md:w-[367px] rounded-lg p-8 pb-10 bg-black/20">
            <svg class="w-6 h-6 text-white" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" d="M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0z" />
            </svg>
            <h3 class="text-[20px] font-semibold text-white mt-5 mb-2.5">Isolated vendor portals</h3>
            <p class="text-sm text-brand-muted leading-relaxed">Contractors enter unit prices through private token URLs without access to other bidders.</p>
          </div>

          <div class="w-full md:w-[367px] rounded-lg p-8 pb-10 bg-black/20">
            <svg class="w-6 h-6 text-white" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
            <h3 class="text-[20px] font-semibold text-white mt-5 mb-2.5">Exact unit arithmetic</h3>
            <p class="text-sm text-brand-muted leading-relaxed">Deterministic backend math computes line totals and surfaces missing mandatory scope items.</p>
          </div>

          <div class="w-full md:w-[367px] rounded-lg p-8 pb-10 bg-black/20">
            <svg class="w-6 h-6 text-white" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
            </svg>
            <h3 class="text-[20px] font-semibold text-white mt-5 mb-2.5">Governance justifications</h3>
            <p class="text-sm text-brand-muted leading-relaxed">Choosing a vendor other than the lowest compliant bid requires a recorded written explanation.</p>
          </div>

          <div class="w-full md:w-[367px] rounded-lg p-8 pb-10 bg-black/20">
            <svg class="w-6 h-6 text-white" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" d="M13.828 10.172a4 4 0 00-5.656 0l-4 4a4 4 0 105.656 5.656l1.102-1.101m-.758-4.899a4 4 0 005.656 0l4-4a4 4 0 00-5.656-5.656l-1.1 1.1" />
            </svg>
            <h3 class="text-[20px] font-semibold text-white mt-5 mb-2.5">Direct Claude connector</h3>
            <p class="text-sm text-brand-muted leading-relaxed">Connects straight to your existing Claude account via standard Streamable HTTP MCP.</p>
          </div>

          <div class="w-full md:w-[367px] rounded-lg p-8 pb-10 bg-black/20">
            <svg class="w-6 h-6 text-white" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z" />
            </svg>
            <h3 class="text-[20px] font-semibold text-white mt-5 mb-2.5">Browser-verified hashes</h3>
            <p class="text-sm text-brand-muted leading-relaxed">Cryptographic nonces reveal after deadline so bidders can verify their receipts client-side.</p>
          </div>
        </div>
      </div>
    </section>

    <!-- 5. Volopay Exact #custom-content-block + #table5 (2-Column 33.4% / 66.6% Borderless Zebra Feature Table) -->
    <section id="compare" class="bg-white pt-[75px] pb-10 border-b border-brand-line/50">
      <div class="max-w-[1280px] mx-auto px-5">
        <div class="max-w-3xl mb-10">
          <h2 class="text-3xl sm:text-[48px] font-semibold text-brand-ink leading-[1.25] tracking-tight mb-4">
            Why businesses prefer NoPeek
          </h2>
          <p class="text-[18px] sm:text-[20px] text-brand-muted leading-[1.6]">
            An impartial sealed-quote workflow that replaces scattered spreadsheets, message leaks, and one-sided estimates.
          </p>
        </div>

        <div class="overflow-x-auto">
          <table class="w-full border-collapse text-sm sm:text-base">
            <thead>
              <tr>
                <th class="w-[33.4%] text-left text-[18px] font-semibold text-brand py-4 px-4">NoPeek features</th>
                <th class="w-[66.6%] text-center text-[18px] font-semibold text-brand py-4 px-4">How NoPeek delivers</th>
              </tr>
            </thead>
            <tbody>
              <tr class="bg-brand-zebra">
                <td class="p-4 text-left text-brand-ink font-medium">Time-locked quote vaults</td>
                <td class="p-4 text-center text-brand-body">Withholds all submitted vendor prices until your exact closing timestamp passes.</td>
              </tr>
              <tr class="bg-white">
                <td class="p-4 text-left text-brand-ink font-medium">Instant drafting from Claude</td>
                <td class="p-4 text-center text-brand-body">Turns unstructured emails, notes, or specs into standardized line-item tables in seconds.</td>
              </tr>
              <tr class="bg-brand-zebra">
                <td class="p-4 text-left text-brand-ink font-medium">Human review before sealing</td>
                <td class="p-4 text-center text-brand-body">Lets your team edit quantities, units, mandatory rules, and deadlines before publishing.</td>
              </tr>
              <tr class="bg-white">
                <td class="p-4 text-left text-brand-ink font-medium">Frozen bidder scope</td>
                <td class="p-4 text-center text-brand-body">Locks every line item once opened so all contractors quote on identical terms.</td>
              </tr>
              <tr class="bg-brand-zebra">
                <td class="p-4 text-left text-brand-ink font-medium">Zero-login vendor dropboxes</td>
                <td class="p-4 text-center text-brand-body">Gives each vendor a private submission URL with no signup or app installation needed.</td>
              </tr>
              <tr class="bg-white">
                <td class="p-4 text-left text-brand-ink font-medium">Cryptographic receipt proofs</td>
                <td class="p-4 text-center text-brand-body">Generates a SHA-256 commitment digest upon submission that can be verified after unlock.</td>
              </tr>
              <tr class="bg-brand-zebra">
                <td class="p-4 text-left text-brand-ink font-medium">Automatic exclusion detection</td>
                <td class="p-4 text-center text-brand-body">Computes normalized totals and highlights any quote that skipped a mandatory item.</td>
              </tr>
              <tr class="bg-white">
                <td class="p-4 text-left text-brand-ink font-medium">Accountable award history</td>
                <td class="p-4 text-center text-brand-body">Requires a recorded written reason whenever a higher-priced bid is selected over the lowest.</td>
              </tr>
              <tr class="bg-brand-zebra">
                <td class="p-4 text-left text-brand-ink font-medium">No per-quote AI fees</td>
                <td class="p-4 text-center text-brand-body">Runs deterministically on standard server rules using your customer&apos;s own Claude plan.</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>

    <!-- 6. Active Quote Rooms Feed (#ffffff) -->
    <section id="rooms" class="bg-white py-16">
      <div class="max-w-[1280px] mx-auto px-5">
        <div class="flex flex-wrap items-center justify-between gap-3 mb-6">
          <div>
            <h2 class="text-2xl sm:text-3xl font-bold text-brand-ink">Active Quote Rooms</h2>
            <p class="text-xs text-brand-muted mt-1">Rooms created from Claude or this workspace appear here.</p>
          </div>
          <button id="btn-refresh-rooms" type="button" class="btn-outline-gray px-4 py-2 text-xs cursor-pointer">
            Refresh
          </button>
        </div>
        <div class="space-y-3">${roomsHtml}</div>
      </div>
    </section>

    <!-- 7. Pre-Footer Full-Bleed #4b4efc Banner (Volopay Pattern) -->
    <section class="bg-brand py-14 px-5">
      <div class="max-w-[1280px] mx-auto flex flex-col md:flex-row items-start md:items-center justify-between gap-6">
        <div>
          <h2 class="text-3xl sm:text-[42px] font-bold text-white/65 tracking-tight leading-tight">
            Ready for fair vendor quotes?
          </h2>
          <p class="text-sm text-white/90 mt-1.5">
            Open the live scenario and test the sealed vault lock yourself.
          </p>
        </div>
        <button id="btn-footer-demo" type="button" class="bg-white text-brand hover:bg-brand-soft font-ui font-bold text-sm px-6 py-3 rounded-[4px] cursor-pointer shrink-0">
          Launch Live Demo
        </button>
      </div>
    </section>
  `;
}

function renderRoomShell() {
  const room = state.activeRoom;
  if (!room) return '';

  const personaTabs = [
    `<button data-switch-persona="organizer" type="button" class="font-ui px-3 py-1.5 rounded-[4px] text-xs font-semibold transition cursor-pointer ${
      state.activeView === 'organizer'
        ? 'bg-brand text-white'
        : 'bg-white text-brand-ink border border-[#d7d7d7] hover:border-brand'
    }">Organizer</button>`,
    ...room.vendor_slots.map((v) => {
      const isSelected = state.activeView === 'vendor' && state.vendorToken === v.invite_token;
      const dot = v.submitted
        ? '<span class="w-1.5 h-1.5 rounded-full bg-[#10b981]"></span>'
        : '<span class="w-1.5 h-1.5 rounded-full bg-amber-400"></span>';
      return `<button data-switch-vendor="${escapeHtml(v.invite_token)}" type="button" class="font-ui inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[4px] text-xs font-semibold transition cursor-pointer ${
        isSelected
          ? 'bg-brand text-white'
          : 'bg-white text-brand-ink border border-[#d7d7d7] hover:border-brand'
      }">${dot}<span>${escapeHtml(v.vendor_name)}</span></button>`;
    }),
  ].join('');

  return `
    <!-- Role & Vault Controls -->
    <div class="no-print mb-6 flex flex-col lg:flex-row lg:items-center justify-between gap-3 bg-brand-band border border-brand-line rounded-lg p-3.5">
      <div class="flex flex-wrap items-center gap-2">
        <a href="#home" class="font-ui text-xs font-bold text-brand hover:underline mr-1">&larr; All Rooms</a>
        <span class="text-brand-line">|</span>
        <span class="text-xs font-ui font-semibold text-brand-muted mr-1">View as:</span>
        ${personaTabs}
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button id="btn-test-claude-guard" type="button" class="btn-outline-gray px-3.5 py-1.5 text-xs cursor-pointer">
          Test Quote Lock
        </button>
        ${
          room.status === 'sealed' && !room.is_unlocked
            ? `<button id="btn-fast-forward" type="button" class="btn-primary px-3.5 py-1.5 text-xs cursor-pointer">
                 Unlock Now
               </button>`
            : ''
        }
      </div>
    </div>

    ${renderMcpGuardPanel()}

    ${state.activeView === 'vendor' ? renderVendorView() : renderOrganizerView(room)}

    ${renderAuditLog(room)}
  `;
}

function renderMcpGuardPanel() {
  if (!state.mcpCheckResult) return '';
  const r = state.mcpCheckResult;
  const isBlocked = r.blocked;
  return `
    <div class="mb-6 rounded-lg border p-4 mono text-xs ${
      isBlocked ? 'bg-brand-dark text-[#f77171] border-rose-500/60' : 'bg-brand-dark text-[#10b981] border-emerald-500/60'
    }">
      <div class="flex items-center justify-between gap-3 mb-2">
        <div class="font-bold uppercase tracking-wider text-[11px] ${isBlocked ? 'text-[#f77171]' : 'text-[#10b981]'}">
          ${isBlocked ? 'Request Refused (403 Sealed)' : 'Request Allowed (Unlocked)'}
        </div>
        <button id="btn-dismiss-mcp-check" type="button" class="text-slate-400 hover:text-white cursor-pointer">&times;</button>
      </div>
      <pre class="whitespace-pre-wrap text-[11px] leading-relaxed">${escapeHtml(r.text)}</pre>
    </div>
  `;
}

function renderOrganizerView(room) {
  if (room.status === 'draft') {
    return renderDraftEditor(room);
  }
  if (room.status === 'sealed' && !room.is_unlocked) {
    return renderSealedVaultView(room);
  }
  return renderRevealedComparison(room);
}

function renderDraftEditor(room) {
  const f = state.draftForm;
  const itemsHtml = f.line_items
    .map(
      (item, idx) => `
      <div class="grid grid-cols-1 sm:grid-cols-12 gap-2.5 items-center bg-brand-band p-3.5 rounded-lg border border-brand-line">
        <div class="sm:col-span-5">
          <label class="block text-[11px] font-ui font-semibold text-brand-muted mb-1">Work / Item Name</label>
          <input data-item-idx="${idx}" data-field="name" type="text" value="${escapeHtml(item.name)}" class="w-full px-3 py-1.5 rounded-[4px] border border-[#d7d7d7] bg-white text-xs text-brand-ink" />
        </div>
        <div class="sm:col-span-2">
          <label class="block text-[11px] font-ui font-semibold text-brand-muted mb-1">Unit</label>
          <input data-item-idx="${idx}" data-field="unit" type="text" value="${escapeHtml(item.unit)}" class="w-full px-3 py-1.5 rounded-[4px] border border-[#d7d7d7] bg-white text-xs text-brand-ink" />
        </div>
        <div class="sm:col-span-2">
          <label class="block text-[11px] font-ui font-semibold text-brand-muted mb-1">Quantity</label>
          <input data-item-idx="${idx}" data-field="quantity" type="number" min="0.01" step="any" value="${escapeHtml(item.quantity)}" class="w-full px-3 py-1.5 rounded-[4px] border border-[#d7d7d7] bg-white text-xs text-brand-ink" />
        </div>
        <div class="sm:col-span-2 flex items-center gap-2 pt-4">
          <input data-item-idx="${idx}" data-field="is_mandatory" id="mand-${idx}" type="checkbox" ${item.is_mandatory ? 'checked' : ''} class="rounded border-[#d7d7d7] accent-[#4b4efc]" />
          <label for="mand-${idx}" class="text-xs font-semibold text-brand-ink">Mandatory</label>
        </div>
        <div class="sm:col-span-1 text-right pt-3">
          <button data-remove-item="${idx}" type="button" class="text-xs font-ui font-bold text-[#e11d48] hover:underline cursor-pointer">Remove</button>
        </div>
      </div>`
    )
    .join('');

  const vendorsHtml = f.vendor_names
    .map(
      (vn, idx) => `
      <div class="flex items-center gap-2">
        <input data-vendor-idx="${idx}" type="text" value="${escapeHtml(vn)}" class="flex-1 px-3 py-2 rounded-[4px] border border-[#d7d7d7] bg-white text-xs text-brand-ink" />
        ${
          f.vendor_names.length > 1
            ? `<button data-remove-vendor="${idx}" type="button" class="text-sm text-[#e11d48] hover:text-rose-800 font-bold cursor-pointer">&times;</button>`
            : ''
        }
      </div>`
    )
    .join('');

  return `
    <div class="bg-white rounded-lg border border-brand-line p-6 sm:p-8 shadow-frame">
      <div class="flex flex-wrap items-center justify-between gap-4 pb-5 border-b border-brand-line">
        <div>
          <div class="flex items-center gap-2">
            ${statusBadge(room.status)}
            <span class="mono text-xs text-brand-muted">${escapeHtml(room.id)}</span>
          </div>
          <h2 class="text-2xl font-bold text-brand-ink mt-2">Review &amp; Edit Before Sealing</h2>
          <p class="text-xs text-brand-body mt-0.5">
            Adjust quantities, mandatory items, or invited vendors. Once sealed, the scope locks for all bidders.
          </p>
        </div>
        <div class="flex items-center gap-2.5">
          <button id="btn-save-draft" type="button" class="btn-outline-gray px-4 py-2 text-xs cursor-pointer">
            Save Changes
          </button>
          <button id="btn-seal-vault" type="button" class="btn-primary px-5 py-2 text-xs cursor-pointer">
            Seal &amp; Open Vendor Links
          </button>
        </div>
      </div>

      <div class="mt-6 grid grid-cols-1 md:grid-cols-3 gap-4">
        <div class="md:col-span-2">
          <label class="block text-xs font-ui font-bold text-brand-ink mb-1">Project Title</label>
          <input id="draft-title" type="text" value="${escapeHtml(f.title)}" class="w-full px-3 py-2 rounded-[4px] border border-[#d7d7d7] text-sm font-medium text-brand-ink" />
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block text-xs font-ui font-bold text-brand-ink mb-1">Currency</label>
            <select id="draft-currency" class="w-full px-3 py-2 rounded-[4px] border border-[#d7d7d7] text-sm bg-white text-brand-ink">
              <option value="INR" ${f.currency === 'INR' ? 'selected' : ''}>INR (₹)</option>
              <option value="USD" ${f.currency === 'USD' ? 'selected' : ''}>USD ($)</option>
              <option value="SGD" ${f.currency === 'SGD' ? 'selected' : ''}>SGD ($)</option>
              <option value="EUR" ${f.currency === 'EUR' ? 'selected' : ''}>EUR (€)</option>
            </select>
          </div>
          <div>
            <label class="block text-xs font-ui font-bold text-brand-ink mb-1">Lock Duration (hrs)</label>
            <input id="draft-hours" type="number" min="1" max="720" value="${escapeHtml(f.unlock_hours)}" class="w-full px-3 py-2 rounded-[4px] border border-[#d7d7d7] text-sm text-brand-ink" />
          </div>
        </div>
      </div>

      <div class="mt-4">
        <label class="block text-xs font-ui font-bold text-brand-ink mb-1">Scope Notes</label>
        <textarea id="draft-desc" rows="2" class="w-full px-3 py-2 rounded-[4px] border border-[#d7d7d7] text-xs text-brand-ink">${escapeHtml(f.description)}</textarea>
      </div>

      <div class="mt-6">
        <div class="flex items-center justify-between mb-2.5">
          <h3 class="text-sm font-bold text-brand-ink">Standardized Line Items</h3>
          <button id="btn-add-line-item" type="button" class="text-xs font-ui font-bold text-brand hover:underline cursor-pointer">+ Add Line Item</button>
        </div>
        <div class="space-y-2.5">${itemsHtml}</div>
      </div>

      <div class="mt-6">
        <div class="flex items-center justify-between mb-2.5">
          <h3 class="text-sm font-bold text-brand-ink">Invited Vendors</h3>
          <button id="btn-add-vendor" type="button" class="text-xs font-ui font-bold text-brand hover:underline cursor-pointer">+ Add Vendor</button>
        </div>
        <div class="grid grid-cols-1 sm:grid-cols-3 gap-2.5">${vendorsHtml}</div>
      </div>
    </div>
  `;
}

function renderSealedVaultView(room) {
  const submitted = room.vendor_slots.filter((v) => v.submitted).length;
  const vendorCards = room.vendor_slots
    .map((v) => {
      const link = `${window.location.origin}/#room=${room.id}&vendor=${v.invite_token}`;
      return `
        <div class="rounded-lg border p-5 bg-white ${v.submitted ? 'border-emerald-300' : 'border-brand-line'}">
          <div class="flex items-start justify-between gap-2">
            <div>
              <div class="font-bold text-base text-brand-ink">${escapeHtml(v.vendor_name)}</div>
              <div class="text-[11px] mt-0.5 ${v.submitted ? 'text-[#047857] font-semibold' : 'text-brand-muted font-medium'}">
                ${v.submitted ? `Deposited ${formatDateTime(v.submitted_at)}` : 'Awaiting submission'}
              </div>
            </div>
            <span class="px-2 py-0.5 rounded-[4px] text-[11px] font-ui font-bold ${
              v.submitted ? 'bg-emerald-50 text-[#047857] border border-emerald-200' : 'bg-[#f7f8fb] text-[#535d70] border border-[#e4e8f0]'
            }">${v.submitted ? 'Sealed' : 'Pending'}</span>
          </div>

          <div class="mt-3.5 p-3 rounded-[4px] bg-brand-zebra border border-brand-line text-[11px] mono text-brand-body">
            ${
              v.submitted
                ? `Price: Hidden until deadline<br/>Receipt: ${escapeHtml(v.receipt_hash.slice(0, 22))}...`
                : 'No quote deposited yet.'
            }
          </div>

          <div class="mt-3.5 flex items-center gap-2">
            <button data-switch-vendor="${escapeHtml(v.invite_token)}" type="button" class="btn-primary flex-1 px-3 py-2 text-xs cursor-pointer">
              ${v.submitted ? 'View Receipt' : 'Submit Quote'}
            </button>
            <button data-copy-link="${escapeHtml(link)}" type="button" class="btn-outline-gray px-3 py-2 text-xs cursor-pointer">
              Copy Link
            </button>
          </div>
        </div>
      `;
    })
    .join('');

  const lockedItems = room.line_items
    .map(
      (item, idx) => `
      <tr class="${idx % 2 === 0 ? 'bg-brand-zebra' : 'bg-white'} border-t border-brand-line">
        <td class="py-2.5 px-4 font-semibold text-brand-ink">${escapeHtml(item.name)}</td>
        <td class="py-2.5 px-4 text-brand-body">${escapeHtml(item.quantity)} ${escapeHtml(item.unit)}</td>
        <td class="py-2.5 px-4">
          ${
            item.is_mandatory
              ? '<span class="px-2 py-0.5 rounded-[4px] bg-brand-soft text-brand border border-brand-tint text-[11px] font-ui font-semibold">Mandatory</span>'
              : '<span class="px-2 py-0.5 rounded-[4px] bg-[#f7f8fb] text-[#535d70] border border-[#e4e8f0] text-[11px] font-ui font-semibold">Optional</span>'
          }
        </td>
      </tr>`
    )
    .join('');

  return `
    <div class="rounded-lg bg-brand-dark text-white p-6 sm:p-8">
      <div class="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <div class="flex items-center gap-2.5">
            <span class="px-2.5 py-0.5 rounded-[4px] text-xs font-ui font-semibold bg-brand text-white">Sealed</span>
            <span class="mono text-xs text-brand-muted">${escapeHtml(room.id)}</span>
          </div>
          <h2 class="text-2xl sm:text-3xl font-bold mt-2">${escapeHtml(room.title)}</h2>
          <p class="text-xs text-[#e5e5e5]/80 mt-1">${escapeHtml(room.description)}</p>
        </div>

        <div class="bg-black/25 rounded-lg px-5 py-4 text-center shrink-0">
          <div class="text-[11px] font-ui text-slate-300 font-semibold">Unlocks in</div>
          <div id="live-countdown" class="mono text-2xl font-bold text-white mt-1">${formatCountdown(room.remaining_seconds)}</div>
          <div class="text-[11px] text-slate-300 mt-1">${submitted} of ${room.vendor_slots.length} quotes inside</div>
        </div>
      </div>

      <div class="mt-5 pt-4 border-t border-white/10 text-xs text-[#e5e5e5]/85">
        Quoted prices remain hidden to all users until <strong class="text-white">${formatDateTime(room.unlock_at)}</strong>.
      </div>
    </div>

    <div class="mt-6 grid grid-cols-1 md:grid-cols-3 gap-5">${vendorCards}</div>

    <div class="mt-6 bg-white rounded-lg border border-brand-line p-5">
      <h3 class="text-sm font-bold text-brand-ink mb-3">Locked Scope (${formatDateTime(room.locked_at)})</h3>
      <div class="overflow-x-auto border border-brand-line rounded-lg">
        <table class="w-full text-left text-xs">
          <thead>
            <tr class="text-xs font-ui text-brand font-bold bg-white">
              <th class="py-2.5 px-4">Line Item</th>
              <th class="py-2.5 px-4">Quantity</th>
              <th class="py-2.5 px-4">Requirement</th>
            </tr>
          </thead>
          <tbody>${lockedItems}</tbody>
        </table>
      </div>
    </div>
  `;
}

function renderRevealedComparison(room) {
  const quotes = room.quotes || [];
  const itemHeaders = room.line_items;

  const summaryCards = quotes
    .map((q) => {
      if (!q.submitted) {
        return `
          <div class="rounded-lg border border-dashed border-[#d7d7d7] bg-brand-band p-5">
            <div class="font-bold text-sm text-brand-body">${escapeHtml(q.vendor_name)}</div>
            <div class="text-xs text-brand-muted mt-1">Did not submit before deadline.</div>
          </div>`;
      }

      const isAwarded = room.awarded_slot_id === q.slot_id;
      const cardBorder = isAwarded
        ? 'border-brand ring-2 ring-brand-tint bg-brand-soft/30'
        : q.is_lowest_compliant
          ? 'border-[#10b981] bg-white'
          : !q.is_compliant
            ? 'border-rose-300 bg-white'
            : 'border-brand-line bg-white';

      const badge = isAwarded
        ? '<span class="px-2.5 py-0.5 rounded-[4px] text-[11px] font-ui font-bold bg-brand text-white">Awarded</span>'
        : q.is_lowest_compliant
          ? '<span class="px-2.5 py-0.5 rounded-[4px] text-[11px] font-ui font-bold bg-[#10b981] text-white">Lowest Compliant</span>'
          : !q.is_compliant
            ? `<span class="px-2.5 py-0.5 rounded-[4px] text-[11px] font-ui font-bold bg-[#e11d48] text-white">Incomplete (${q.missing_mandatory_items.length} excluded)</span>`
            : `<span class="px-2.5 py-0.5 rounded-[4px] text-[11px] font-ui font-semibold bg-[#f7f8fb] text-[#535d70] border border-[#e4e8f0]">+${formatMoney(room.currency, q.delta_vs_lowest)}</span>`;

      return `
        <div class="rounded-lg border p-5 flex flex-col justify-between ${cardBorder}">
          <div>
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="font-bold text-base text-brand-ink">${escapeHtml(q.vendor_name)}</div>
              ${badge}
            </div>
            <div class="mono text-2xl font-bold text-brand-ink mt-3">${formatMoney(room.currency, q.computed_total)}</div>
            ${
              !q.is_compliant
                ? `<div class="mt-2.5 p-2.5 rounded-[4px] bg-rose-50 border border-rose-200 text-rose-900 text-[11px] font-medium">
                     Excluded mandatory item: ${escapeHtml(q.missing_mandatory_items.join(', '))}
                   </div>`
                : ''
            }
            ${
              q.unbalanced_warnings && q.unbalanced_warnings.length
                ? `<div class="mt-2 p-2 rounded-[4px] bg-amber-50 border border-amber-200 text-amber-900 text-[11px] font-medium">
                     Median outlier: ${escapeHtml(q.unbalanced_warnings.join('; '))}
                   </div>`
                : ''
            }
            ${q.notes ? `<p class="mt-2 text-xs text-brand-body italic">"${escapeHtml(q.notes)}"</p>` : ''}
            <div class="mt-3 pt-3 border-t border-brand-line flex items-center justify-between gap-2 text-[11px]">
              <span class="mono text-brand-muted">SHA-256: ${escapeHtml(q.receipt_hash.slice(0, 12))}...</span>
              <button data-verify-slot="${escapeHtml(q.slot_id)}" type="button" class="font-ui font-bold text-brand hover:underline cursor-pointer">
                Verify Hash
              </button>
            </div>
          </div>
          ${
            room.status !== 'awarded'
              ? `<button data-award-slot="${escapeHtml(q.slot_id)}" data-is-lowest="${q.is_lowest_compliant ? '1' : '0'}" data-vendor-name="${escapeHtml(q.vendor_name)}" type="button" class="mt-4 w-full py-2 text-xs cursor-pointer ${
                  q.is_lowest_compliant ? 'btn-primary' : 'btn-outline-gray'
                }">
                  ${q.is_lowest_compliant ? 'Award Contract' : 'Award Anyway (Reason Required)'}
                </button>`
              : ''
          }
        </div>
      `;
    })
    .join('');

  const matrixRows = itemHeaders
    .map((item, idx) => {
      const cells = quotes
        .map((q) => {
          if (!q.submitted) return '<td class="py-3 px-4 text-brand-muted">No quote</td>';
          const line = q.lines.find((l) => l.line_item_id === item.id);
          if (!line || line.is_excluded) {
            return `<td class="py-3 px-4">
              <span class="px-2 py-0.5 rounded-[4px] text-[11px] font-ui font-semibold ${
                item.is_mandatory ? 'bg-rose-50 text-[#e11d48] border border-rose-200' : 'bg-[#f7f8fb] text-[#535d70]'
              }">${item.is_mandatory ? 'Excluded (Mandatory)' : 'Not included'}</span>
            </td>`;
          }
          return `<td class="py-3 px-4 mono text-xs">
            <div class="font-semibold text-brand-ink">${formatMoney(room.currency, line.line_total)}</div>
            <div class="text-[10px] text-brand-muted">${line.unit_price} / ${escapeHtml(item.unit)}</div>
            ${
              line.outlier_flag
                ? `<div class="text-[10px] font-semibold ${line.outlier_flag === 'low' ? 'text-amber-700' : 'text-[#e11d48]'}">${line.deviation_pct > 0 ? '+' : ''}${line.deviation_pct}% vs median</div>`
                : ''
            }
          </td>`;
        })
        .join('');
      return `
        <tr class="${idx % 2 === 0 ? 'bg-brand-zebra' : 'bg-white'} border-t border-brand-line">
          <td class="py-3 px-4">
            <div class="font-semibold text-xs text-brand-ink">${escapeHtml(item.name)}</div>
            <div class="text-[11px] text-brand-muted">${escapeHtml(item.quantity)} ${escapeHtml(item.unit)} &bull; ${item.is_mandatory ? 'Mandatory' : 'Optional'}</div>
          </td>
          ${cells}
        </tr>
      `;
    })
    .join('');

  return `
    <div class="bg-white rounded-lg border border-brand-line p-6 sm:p-8 shadow-frame">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div class="flex items-center gap-2">
            ${statusBadge(room.status)}
            <span class="mono text-xs text-brand-muted">${escapeHtml(room.id)}</span>
          </div>
          <h2 class="text-2xl sm:text-3xl font-bold text-brand-ink mt-2">${escapeHtml(room.title)}</h2>
          ${
            room.status === 'awarded' && room.award_reason
              ? `<p class="mt-3 text-xs font-medium text-brand-ink bg-brand-soft border border-brand-tint px-3.5 py-2.5 rounded-[4px]">
                   <strong class="text-brand">Award Justification:</strong> ${escapeHtml(room.award_reason)}
                 </p>`
              : ''
          }
        </div>
        <div class="no-print flex flex-wrap items-center gap-2 shrink-0">
          <button id="btn-print-summary" type="button" class="btn-outline-gray px-4 py-2 text-xs cursor-pointer">
            Print / Save PDF
          </button>
          <button id="btn-export-proof" type="button" class="btn-outline-gray px-4 py-2 text-xs cursor-pointer">
            Export Audit Proof (.json)
          </button>
        </div>
      </div>

      <div class="mt-6 grid grid-cols-1 md:grid-cols-3 gap-5">${summaryCards}</div>

      <div class="mt-8">
        <h3 class="text-sm font-bold text-brand-ink mb-3">Side-by-Side Comparison</h3>
        <div class="overflow-x-auto border border-brand-line rounded-lg">
          <table class="w-full text-left text-xs">
            <thead class="bg-white text-brand font-ui font-bold">
              <tr>
                <th class="py-3 px-4">Line Item</th>
                ${quotes.map((q) => `<th class="py-3 px-4">${escapeHtml(q.vendor_name)}</th>`).join('')}
              </tr>
            </thead>
            <tbody>${matrixRows}</tbody>
          </table>
        </div>
      </div>
    </div>
  `;
}

function renderVendorView() {
  const p = state.vendorPortal;
  if (!p) return '';

  if (p.room_status === 'draft') {
    return `
      <div class="bg-white rounded-lg border border-brand-line p-8 text-center">
        <h2 class="text-xl font-bold text-brand-ink">Scope Not Sealed Yet</h2>
        <p class="text-sm text-brand-body mt-2">
          The organizer is still finalizing line items. Switch to <strong>Organizer</strong> and seal the room first.
        </p>
      </div>
    `;
  }

  if (p.submitted) {
    return `
      <div class="bg-white rounded-lg border border-emerald-300 p-6 sm:p-8 shadow-frame">
        <div class="inline-flex items-center px-3 py-1 rounded-[4px] bg-emerald-50 text-[#047857] border border-emerald-200 text-xs font-ui font-bold">
          Sealed Quote Deposited
        </div>
        <h2 class="text-2xl font-bold text-brand-ink mt-3">${escapeHtml(p.vendor_name)} — ${escapeHtml(p.title)}</h2>
        <p class="text-sm text-brand-body mt-1">
          Submitted at ${formatDateTime(p.submitted_at)}. Your figures remain sealed until ${formatDateTime(p.unlock_at)}.
        </p>

        <div class="mt-5 p-4 rounded-lg bg-brand-zebra border border-brand-line">
          <div class="text-[11px] font-ui font-bold text-brand-muted uppercase tracking-wider">SHA-256 Sealed Receipt</div>
          <div class="mono text-xs sm:text-sm text-brand-ink break-all mt-1">${escapeHtml(p.receipt_hash)}</div>
        </div>

        <div class="mt-6">
          <h3 class="text-sm font-bold text-brand-ink mb-2">Submitted Breakdown</h3>
          <div class="border border-brand-line rounded-lg overflow-hidden">
            <table class="w-full text-left text-xs">
              <thead class="bg-white text-brand font-ui font-bold">
                <tr>
                  <th class="py-2.5 px-4">Item</th>
                  <th class="py-2.5 px-4">Qty</th>
                  <th class="py-2.5 px-4">Unit Price</th>
                  <th class="py-2.5 px-4">Line Total</th>
                </tr>
              </thead>
              <tbody>
                ${p.submitted_lines
                  .map(
                    (l, idx) => `<tr class="${idx % 2 === 0 ? 'bg-brand-zebra' : 'bg-white'} border-t border-brand-line">
                      <td class="py-2.5 px-4 font-semibold text-brand-ink">${escapeHtml(l.name)}</td>
                      <td class="py-2.5 px-4 text-brand-body">${escapeHtml(l.quantity)} ${escapeHtml(l.unit)}</td>
                      <td class="py-2.5 px-4 mono">${l.is_excluded ? 'Excluded' : formatMoney(p.currency, l.unit_price)}</td>
                      <td class="py-2.5 px-4 mono font-semibold">${l.is_excluded ? '—' : formatMoney(p.currency, l.unit_price * l.quantity)}</td>
                    </tr>`
                  )
                  .join('')}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    `;
  }

  if (p.is_unlocked) {
    return `
      <div class="bg-white rounded-lg border border-brand-line p-8 text-center">
        <h2 class="text-xl font-bold text-brand-ink">Submission Window Closed</h2>
        <p class="text-sm text-brand-body mt-2">The deadline (${formatDateTime(p.unlock_at)}) has passed.</p>
      </div>
    `;
  }

  const rowsHtml = p.line_items
    .map(
      (item, idx) => `
      <tr class="${idx % 2 === 0 ? 'bg-brand-zebra' : 'bg-white'} border-t border-brand-line">
        <td class="py-3 px-4">
          <div class="font-semibold text-xs text-brand-ink">${escapeHtml(item.name)}</div>
          <div class="text-[11px] text-brand-muted">${item.is_mandatory ? 'Mandatory item' : 'Optional'}</div>
        </td>
        <td class="py-3 px-4 text-xs text-brand-body">${escapeHtml(item.quantity)} ${escapeHtml(item.unit)}</td>
        <td class="py-3 px-4">
          <input data-bid-price="${escapeHtml(item.id)}" data-qty="${escapeHtml(item.quantity)}" type="number" min="0" step="any" placeholder="0.00" class="w-32 px-2.5 py-1.5 rounded-[4px] border border-[#d7d7d7] bg-white text-xs mono text-brand-ink" />
        </td>
        <td class="py-3 px-4">
          <label class="inline-flex items-center gap-1.5 text-xs text-brand-body cursor-pointer">
            <input data-bid-exclude="${escapeHtml(item.id)}" type="checkbox" class="rounded border-[#d7d7d7] accent-[#4b4efc]" />
            <span>Exclude</span>
          </label>
        </td>
        <td class="py-3 px-4 mono text-xs font-semibold text-brand-ink" id="line-subtotal-${escapeHtml(item.id)}">${formatMoney(p.currency, 0)}</td>
      </tr>
    `
    )
    .join('');

  return `
    <div class="bg-white rounded-lg border border-brand-line p-6 sm:p-8 shadow-frame">
      <div class="flex flex-wrap items-start justify-between gap-4">
        <div>
          <span class="px-2.5 py-0.5 rounded-[4px] bg-brand-soft text-brand border border-brand-tint text-xs font-ui font-bold">
            Vendor Submission: ${escapeHtml(p.vendor_name)}
          </span>
          <h2 class="text-2xl font-bold text-brand-ink mt-2">${escapeHtml(p.title)}</h2>
          <p class="text-xs text-brand-body mt-1">${escapeHtml(p.description)}</p>
        </div>
        <div class="text-right text-xs text-brand-muted">
          <div>Seals until</div>
          <div class="font-bold text-brand-ink">${formatDateTime(p.unlock_at)}</div>
        </div>
      </div>

      <div class="mt-6 border border-brand-line rounded-lg overflow-x-auto">
        <table class="w-full text-left">
          <thead class="bg-white text-xs font-ui text-brand font-bold">
            <tr>
              <th class="py-3 px-4">Line Item</th>
              <th class="py-3 px-4">Quantity</th>
              <th class="py-3 px-4">Unit Price (${escapeHtml(p.currency)})</th>
              <th class="py-3 px-4">Not Included?</th>
              <th class="py-3 px-4">Line Total</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>

      <div class="mt-5 flex flex-col sm:flex-row sm:items-end justify-between gap-4">
        <div class="flex-1">
          <label class="block text-xs font-ui font-bold text-brand-ink mb-1">Terms / Warranty Notes (Optional)</label>
          <input id="vendor-notes" type="text" placeholder="e.g., Includes 5-year warranty, GST extra..." class="w-full px-3 py-2 rounded-[4px] border border-[#d7d7d7] text-xs text-brand-ink" />
        </div>
        <div class="text-right shrink-0">
          <div class="text-[11px] text-brand-muted">Quote Total Preview</div>
          <div id="vendor-grand-total" class="mono text-xl font-bold text-brand-ink">${formatMoney(p.currency, 0)}</div>
        </div>
      </div>

      <div class="mt-5 flex justify-end">
        <button id="btn-submit-vendor-bid" type="button" class="btn-primary px-6 py-2.5 text-sm cursor-pointer">
          Seal &amp; Submit Quote
        </button>
      </div>
    </div>
  `;
}

function renderAuditLog(room) {
  const logs = room.audit_logs || [];
  const chain = room.audit_chain || { valid: true, checked_entries: logs.length, head_hash: null };
  const chainBadge = chain.valid
    ? `<span class="mono text-[11px] px-2.5 py-0.5 rounded-[4px] bg-emerald-50 text-[#047857] border border-emerald-200 font-semibold">
         SHA-256 Chain Verified (${escapeHtml(chain.checked_entries)})${chain.head_hash ? ` &bull; ${escapeHtml(chain.head_hash.slice(0, 10))}` : ''}
       </span>`
    : `<span class="mono text-[11px] px-2.5 py-0.5 rounded-[4px] bg-rose-50 text-[#e11d48] border border-rose-200 font-semibold">
         Chain Integrity Failed
       </span>`;

  const rows = logs
    .map(
      (log, idx) => `
      <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-1 py-2.5 px-4 ${idx % 2 === 0 ? 'bg-brand-zebra' : 'bg-white'} border-t border-brand-line text-xs">
        <div class="flex items-center gap-2.5">
          <span class="mono text-[11px] px-2 py-0.5 rounded-[4px] bg-brand-soft text-brand font-semibold">${escapeHtml(log.action)}</span>
          <span class="text-brand-ink">${escapeHtml(log.details)}</span>
        </div>
        <div class="mono text-[11px] text-brand-muted shrink-0">
          ${log.entry_hash ? `#${escapeHtml(log.entry_hash.slice(0, 8))} &bull; ` : ''}${escapeHtml(log.actor)} &bull; ${formatDateTime(log.created_at)}
        </div>
      </div>`
    )
    .join('');

  return `
    <div class="mt-6 bg-white rounded-lg border border-brand-line overflow-hidden">
      <div class="px-4 py-3 border-b border-brand-line flex flex-wrap items-center justify-between gap-2">
        <h3 class="text-sm font-bold text-brand-ink">Audit Trail</h3>
        ${chainBadge}
      </div>
      <div>${rows}</div>
    </div>
  `;
}

function bindHomeEvents() {
  document.getElementById('btn-home-demo')?.addEventListener('click', seedAndOpenDemo);
  document.getElementById('btn-footer-demo')?.addEventListener('click', seedAndOpenDemo);
  document.getElementById('btn-home-draft')?.addEventListener('click', createQuickBlankDraft);
  document.getElementById('btn-refresh-rooms')?.addEventListener('click', async () => {
    await loadRooms();
    render();
    showToast('Rooms refreshed');
  });
  document.querySelectorAll('[data-open-room]').forEach((btn) => {
    btn.addEventListener('click', () => navigateToHash(`room=${btn.dataset.openRoom}`));
  });
}

function bindRoomEvents() {
  document.querySelectorAll('[data-switch-persona]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const ownerPart = state.ownerToken ? `&owner=${state.ownerToken}` : '';
      navigateToHash(`room=${state.activeRoom.id}${ownerPart}`);
    });
  });

  document.querySelectorAll('[data-switch-vendor]').forEach((btn) => {
    btn.addEventListener('click', () => {
      navigateToHash(`room=${state.activeRoom.id}&vendor=${btn.dataset.switchVendor}`);
    });
  });

  document.querySelectorAll('[data-copy-link]').forEach((btn) => {
    btn.addEventListener('click', () => copyText(btn.dataset.copyLink, 'Vendor link'));
  });

  document.getElementById('btn-test-claude-guard')?.addEventListener('click', async () => {
    try {
      const data = await api(`/api/rooms/${encodeURIComponent(state.activeRoom.id)}/quotes`);
      state.mcpCheckResult = {
        blocked: false,
        text: JSON.stringify(
          data.quotes.map((q) => ({ vendor: q.vendor_name, total: q.computed_total, compliant: q.is_compliant })),
          null,
          2
        ),
      };
    } catch (err) {
      state.mcpCheckResult = {
        blocked: true,
        text: err.message,
      };
    }
    state.activeRoom = await api(`/api/rooms/${encodeURIComponent(state.activeRoom.id)}`);
    render();
  });

  document.getElementById('btn-dismiss-mcp-check')?.addEventListener('click', () => {
    state.mcpCheckResult = null;
    render();
  });

  document.getElementById('btn-fast-forward')?.addEventListener('click', async () => {
    try {
      await api(`/api/rooms/${encodeURIComponent(state.activeRoom.id)}/fast-forward`, { method: 'POST' });
      showToast('Quotes unlocked simultaneously', 'success');
      await syncFromHash();
    } catch (err) {
      showToast(err.message, 'error');
    }
  });

  document.getElementById('btn-print-summary')?.addEventListener('click', () => {
    window.print();
  });

  document.getElementById('btn-export-proof')?.addEventListener('click', () => {
    if (!state.activeRoom) return;
    const bundle = {
      exported_at: new Date().toISOString(),
      room_id: state.activeRoom.id,
      title: state.activeRoom.title,
      currency: state.activeRoom.currency,
      status: state.activeRoom.status,
      unlock_at: state.activeRoom.unlock_at,
      awarded_slot_id: state.activeRoom.awarded_slot_id,
      award_reason: state.activeRoom.award_reason,
      audit_chain: state.activeRoom.audit_chain,
      quotes: state.activeRoom.quotes,
      audit_logs: state.activeRoom.audit_logs,
    };
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `nopeek-proof-${state.activeRoom.id}.json`;
    a.click();
    URL.revokeObjectURL(url);
    showToast('Cryptographic proof bundle downloaded', 'success');
  });

  if (state.activeView === 'organizer' && state.activeRoom?.status === 'draft' && state.draftForm) {
    const syncDraftInputs = () => {
      state.draftForm.title = document.getElementById('draft-title').value;
      state.draftForm.currency = document.getElementById('draft-currency').value;
      state.draftForm.unlock_hours = Number(document.getElementById('draft-hours').value) || 24;
      state.draftForm.description = document.getElementById('draft-desc').value;
      document.querySelectorAll('[data-item-idx]').forEach((el) => {
        const idx = Number(el.dataset.itemIdx);
        const field = el.dataset.field;
        if (field === 'is_mandatory') state.draftForm.line_items[idx][field] = el.checked;
        else if (field === 'quantity') state.draftForm.line_items[idx][field] = Number(el.value) || 1;
        else state.draftForm.line_items[idx][field] = el.value;
      });
      document.querySelectorAll('[data-vendor-idx]').forEach((el) => {
        state.draftForm.vendor_names[Number(el.dataset.vendorIdx)] = el.value;
      });
    };

    document.getElementById('btn-add-line-item')?.addEventListener('click', () => {
      syncDraftInputs();
      state.draftForm.line_items.push({ name: 'New scope item', unit: 'unit', quantity: 1, is_mandatory: true });
      render();
    });
    document.querySelectorAll('[data-remove-item]').forEach((btn) => {
      btn.addEventListener('click', () => {
        syncDraftInputs();
        if (state.draftForm.line_items.length <= 1) {
          showToast('At least one line item is required', 'warning');
          return;
        }
        state.draftForm.line_items.splice(Number(btn.dataset.removeItem), 1);
        render();
      });
    });
    document.getElementById('btn-add-vendor')?.addEventListener('click', () => {
      syncDraftInputs();
      state.draftForm.vendor_names.push(`Vendor ${state.draftForm.vendor_names.length + 1}`);
      render();
    });
    document.querySelectorAll('[data-remove-vendor]').forEach((btn) => {
      btn.addEventListener('click', () => {
        syncDraftInputs();
        state.draftForm.vendor_names.splice(Number(btn.dataset.removeVendor), 1);
        render();
      });
    });

    const saveDraft = async () => {
      syncDraftInputs();
      const unlockAt = new Date(Date.now() + state.draftForm.unlock_hours * 3600 * 1000).toISOString();
      const q = state.ownerToken ? `?owner_token=${encodeURIComponent(state.ownerToken)}` : '';
      return api(`/api/rooms/${encodeURIComponent(state.activeRoom.id)}${q}`, {
        method: 'PATCH',
        body: JSON.stringify({
          title: state.draftForm.title,
          description: state.draftForm.description,
          currency: state.draftForm.currency,
          unlock_at: unlockAt,
          line_items: state.draftForm.line_items.map((li) => ({
            name: li.name,
            unit: li.unit,
            quantity: li.quantity,
            is_mandatory: li.is_mandatory,
          })),
          vendor_names: state.draftForm.vendor_names,
        }),
      });
    };

    document.getElementById('btn-save-draft')?.addEventListener('click', async () => {
      try {
        const updated = await saveDraft();
        state.activeRoom = updated;
        initDraftFormFromRoom(updated);
        showToast('Draft changes saved', 'success');
        render();
      } catch (err) {
        showToast(err.message, 'error');
      }
    });

    document.getElementById('btn-seal-vault')?.addEventListener('click', async () => {
      try {
        await saveDraft();
        const q = state.ownerToken ? `?owner_token=${encodeURIComponent(state.ownerToken)}` : '';
        await api(`/api/rooms/${encodeURIComponent(state.activeRoom.id)}/seal${q}`, { method: 'POST' });
        showToast('Scope frozen and vendor links opened', 'success');
        await syncFromHash();
      } catch (err) {
        showToast(err.message, 'error');
      }
    });
  }

  document.querySelectorAll('[data-verify-slot]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const slot = (state.activeRoom.quotes || []).find((q) => q.slot_id === btn.dataset.verifySlot);
      if (!slot || !slot.canonical_payload) return;
      const digest = await sha256HexBrowser(slot.canonical_payload);
      if (digest === slot.receipt_hash) {
        showToast(`Verified: SHA-256 matches ${digest.slice(0, 16)}...`, 'success');
      } else {
        showToast('Hash mismatch detected', 'error');
      }
    });
  });

  document.querySelectorAll('[data-award-slot]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const isLowest = btn.dataset.isLowest === '1';
      let reason = '';
      if (!isLowest) {
        reason = window.prompt(
          `${btn.dataset.vendorName} is not the lowest compliant quote. Enter a written reason (min 10 chars) for the audit log:`
        );
        if (reason === null) return;
      }
      try {
        const q = state.ownerToken ? `?owner_token=${encodeURIComponent(state.ownerToken)}` : '';
        await api(`/api/rooms/${encodeURIComponent(state.activeRoom.id)}/award${q}`, {
          method: 'POST',
          body: JSON.stringify({ slot_id: btn.dataset.awardSlot, award_reason: reason }),
        });
        showToast(`Awarded to ${btn.dataset.vendorName}`, 'success');
        await syncFromHash();
      } catch (err) {
        showToast(err.message, 'error');
      }
    });
  });

  if (state.activeView === 'vendor' && state.vendorPortal && !state.vendorPortal.submitted) {
    const recalc = () => {
      let grand = 0;
      state.vendorPortal.line_items.forEach((item) => {
        const priceEl = document.querySelector(`[data-bid-price="${item.id}"]`);
        const exclEl = document.querySelector(`[data-bid-exclude="${item.id}"]`);
        const subEl = document.getElementById(`line-subtotal-${item.id}`);
        if (!priceEl || !exclEl || !subEl) return;
        const excluded = exclEl.checked;
        priceEl.disabled = excluded;
        const val = excluded ? 0 : Math.max(0, Number(priceEl.value) || 0);
        const sub = val * item.quantity;
        grand += sub;
        subEl.textContent = excluded ? 'Excluded' : formatMoney(state.vendorPortal.currency, sub);
      });
      const grandEl = document.getElementById('vendor-grand-total');
      if (grandEl) grandEl.textContent = formatMoney(state.vendorPortal.currency, grand);
    };

    document.querySelectorAll('[data-bid-price], [data-bid-exclude]').forEach((el) => {
      el.addEventListener('input', recalc);
      el.addEventListener('change', recalc);
    });

    document.getElementById('btn-submit-vendor-bid')?.addEventListener('click', async () => {
      const prices = state.vendorPortal.line_items.map((item) => {
        const excl = document.querySelector(`[data-bid-exclude="${item.id}"]`).checked;
        const unitPrice = Number(document.querySelector(`[data-bid-price="${item.id}"]`).value) || 0;
        return { line_item_id: item.id, unit_price: unitPrice, is_excluded: excl };
      });
      const notes = document.getElementById('vendor-notes').value;
      try {
        await api(
          `/api/rooms/${encodeURIComponent(state.activeRoom.id)}/vendor/${encodeURIComponent(state.vendorToken)}`,
          { method: 'POST', body: JSON.stringify({ prices, notes }) }
        );
        showToast('Quote sealed with SHA-256 receipt', 'success');
        await syncFromHash();
      } catch (err) {
        showToast(err.message, 'error');
      }
    });
  }
}

function initHeaderEvents() {
  document.getElementById('btn-seed-demo-top')?.addEventListener('click', seedAndOpenDemo);
  const modal = document.getElementById('mcp-modal');
  const openModal = () => modal.classList.remove('hidden');
  document.getElementById('btn-mcp-modal')?.addEventListener('click', openModal);
  document.getElementById('btn-footer-mcp')?.addEventListener('click', openModal);
  document.getElementById('btn-close-mcp-modal')?.addEventListener('click', () => modal.classList.add('hidden'));
  modal?.addEventListener('click', (e) => {
    if (e.target === modal) modal.classList.add('hidden');
  });
  document.getElementById('btn-copy-mcp-url')?.addEventListener('click', () => {
    copyText(state.config.mcp_url, 'MCP URL');
  });
}

window.addEventListener('hashchange', syncFromHash);

(async () => {
  initHeaderEvents();
  await loadConfig();
  await syncFromHash();
})();
