/* =============================================================================
   TTSG DICOM Gateway — Web client (phong cách Odoo)
   Không framework: mỗi "view" là một module nhỏ (His, Worklist, Upload, ...).
   ============================================================================= */
'use strict';

// ---------------------------------------------------------------- tiện ích
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const icon = (name, cls = '') => `<svg class="o-icon ${cls}"><use href="#i-${name}"/></svg>`;
const pad2 = (n) => String(n).padStart(2, '0');
const todayISO = () => { const d = new Date(); return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`; };
const addDaysISO = (iso, days) => { const d = new Date(iso + 'T00:00:00'); d.setDate(d.getDate() + days); return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`; };

/** "2026-11-15T16:10:47" | "2026-11-15 16:10:47" -> "15/11/2026 16:10" */
function fmtDT(s, withSec = false) {
    const m = String(s || '').match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?/);
    if (!m) return s ? esc(s) : '';
    const date = `${m[3]}/${m[2]}/${m[1]}`;
    if (!m[4]) return date;
    return `${date} ${m[4]}:${m[5]}${withSec && m[6] ? ':' + m[6] : ''}`;
}
function fmtDate(s) { return fmtDT(String(s || '').slice(0, 10)); }
function fmtRelative(s) {
    const m = String(s || '').match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):?(\d{2})?/);
    if (!m) return s || '';
    const d = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0));
    const mins = Math.floor((Date.now() - d.getTime()) / 60000);
    if (mins < 1) return 'vừa xong';
    if (mins < 60) return `${mins} phút trước`;
    if (mins < 1440) return `${Math.floor(mins / 60)} giờ trước`;
    return fmtDT(s);
}
function debounce(fn, ms = 300) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

/** fetch JSON; 401 -> về trang đăng nhập. Luôn trả object (kể cả lỗi mạng). */
async function api(url, opts = {}) {
    const init = Object.assign({ headers: {} }, opts);
    if (opts.json !== undefined) {
        init.method = init.method || 'POST';
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(opts.json);
        delete init.json;
    }
    let res;
    try {
        res = await fetch(url, init);
    } catch (err) {
        return { success: false, message: `Không kết nối được máy chủ Gateway (${err.message})`, _network: true };
    }
    if (res.status === 401 && !url.startsWith('/api/auth/login')) {
        window.location.href = '/login';
        return { success: false, message: 'Phiên đăng nhập đã hết hạn' };
    }
    try {
        const data = await res.json();
        data._status = res.status;
        return data;
    } catch (err) {
        return { success: false, message: `Máy chủ trả về dữ liệu không hợp lệ (HTTP ${res.status})`, _status: res.status };
    }
}

const MODALITIES = [
    ['US', 'Siêu âm'], ['ES', 'Nội soi'], ['ECG', 'Điện tâm đồ'], ['EEG', 'Điện não đồ'], ['EMG', 'Điện cơ'],
    ['XC', 'Nội soi TMH / ảnh màu'], ['RESP', 'Hô hấp (HIS)'], ['PFT', 'Đo chức năng hô hấp'], ['BD', 'Đo loãng xương (DEXA)'],
    ['MR', 'Cộng hưởng từ'], ['CT', 'Cắt lớp vi tính'], ['DR', 'X-quang số trực tiếp'], ['CR', 'X-quang kỹ thuật số'],
    ['DOC', 'Báo cáo PDF'], ['OT', 'Cận lâm sàng khác'],
];
const modName = (code) => (MODALITIES.find((m) => m[0] === code) || [code, code])[1];
const SERVICE_PRESETS = [
    ['Sieu am o bung tong quat', 'US'], ['Sieu am tim Doppler mau', 'US'], ['Sieu am tuyen giap - vu', 'US'],
    ['Noi soi da day - dai trang', 'ES'], ['Dien tim thuong 12 chuyen dao', 'ECG'], ['Dien nao do vi tinh (EEG)', 'EEG'],
    ['Dien co va dan truyen than kinh (EMG)', 'EMG'], ['Do mat do xuong toan than DEXA', 'BD'], ['Chup cong huong tu (MRI)', 'MR'],
    ['Chup cat lop vi tinh CT Scanner', 'CT'], ['X-quang so truc tiep (DR)', 'DR'], ['X-quang nguc thang (CR)', 'CR'],
    ['Do chuc nang ho hap (PFT)', 'PFT'], ['Bao cao ket qua chan doan PDF', 'DOC'], ['Dich vu can lam sang khac', 'OT'],
];

// ---------------------------------------------------------------- thông báo & hộp thoại
const Notify = {
    show(message, type = 'info', title = '') {
        const box = $('o-notifications');
        const el = document.createElement('div');
        el.className = `o-notification ${type}`;
        el.innerHTML = `${title ? `<div class="ttl">${esc(title)}</div>` : ''}<div>${esc(message)}</div><button title="Đóng">×</button>`;
        el.querySelector('button').onclick = () => el.remove();
        box.appendChild(el);
        setTimeout(() => el.remove(), type === 'danger' ? 9000 : 5000);
    },
    ok(msg, title) { this.show(msg, 'success', title); },
    err(msg, title) { this.show(msg, 'danger', title); },
    warn(msg, title) { this.show(msg, 'warning', title); },
    result(data, okTitle) { (data && data.success) ? this.ok(data.message || 'Thành công', okTitle) : this.err((data && data.message) || 'Có lỗi xảy ra'); },
};
function showToast(message, isSuccess = true) { Notify.show(message, isSuccess ? 'success' : 'danger'); }

const Dialog = {
    _onClose: null,
    /** buttons: [{label, primary, danger, onClick(): bool|Promise (false = giữ dialog)}] */
    open({ title, body, buttons, size = '', onClose = null }) {
        $('o-dialog-title').textContent = title || '';
        $('o-dialog-body').innerHTML = body || '';
        $('o-dialog').className = `o-dialog ${size}`;
        const footer = $('o-dialog-footer');
        footer.innerHTML = '';
        (buttons || [{ label: 'Đóng' }]).forEach((b) => {
            const btn = document.createElement('button');
            btn.className = `o-btn ${b.primary ? 'o-btn-primary' : b.danger ? 'o-btn-danger' : 'o-btn-secondary'}`;
            btn.innerHTML = b.html || esc(b.label);
            btn.onclick = async () => {
                if (!b.onClick) return Dialog.close();
                btn.disabled = true;
                try {
                    const keep = await b.onClick();
                    if (keep !== false) Dialog.close();
                } finally { btn.disabled = false; }
            };
            footer.appendChild(btn);
        });
        this._onClose = onClose;
        $('o-dialog-backdrop').classList.add('open');
        const first = $('o-dialog-body').querySelector('input:not([type=hidden]):not([disabled]),select,textarea');
        if (first) setTimeout(() => first.focus(), 30);
    },
    close() {
        $('o-dialog-backdrop').classList.remove('open');
        const cb = this._onClose;
        this._onClose = null;
        if (cb) cb();
    },
    confirm(message, { title = 'Xác nhận', ok = 'Đồng ý', danger = false } = {}) {
        return new Promise((resolve) => {
            let answered = false;
            this.open({
                title, size: 'sm',
                body: `<p style="white-space:pre-line">${esc(message)}</p>`,
                buttons: [
                    { label: ok, primary: !danger, danger, onClick: () => { answered = true; resolve(true); } },
                    { label: 'Huỷ bỏ', onClick: () => { answered = true; resolve(false); } },
                ],
                onClose: () => { if (!answered) resolve(false); },
            });
        });
    },
    copyBox(title, label, value) {
        this.open({
            title, size: 'sm',
            body: `<p class="o-small o-muted" style="margin-bottom:8px">${esc(label)}</p>
                   <div style="display:flex;gap:6px"><input class="o-input o-mono" id="dlg-copy-value" readonly value="${esc(value)}">
                   <button class="o-btn o-btn-icon" title="Sao chép" onclick="navigator.clipboard.writeText($('dlg-copy-value').value).then(()=>Notify.ok('Đã sao chép'))">${icon('copy')}</button></div>`,
        });
    },
};

function hl7Html(segments) {
    return (segments || []).map((s) => {
        const e = esc(s);
        return e.replace(/^([A-Z0-9]{3})/, '<span class="seg">$1</span>').replace(/\|/g, '<span class="bar">|</span>');
    }).join('\n');
}

// ---------------------------------------------------------------- khung ứng dụng
const VIEWS = {
    dashboard: { title: 'Tổng quan', admin: true, icon: 'chart', color: '#0f5aa6', load: () => Dash.load() },
    hisorders: { title: 'Chuyển PACS', icon: 'transfer', color: '#1a6f8f', load: () => His.enter() },
    hl7log: { title: 'Nhật ký HL7', icon: 'list', color: '#2690cd', load: () => Hl7Log.enter() },
    worklist: { title: 'Worklist RIS', icon: 'clipboard', color: '#f2734e', load: () => Worklist.load() },
    upload: { title: 'Tải kết quả', icon: 'upload', color: '#0e8fc2', load: () => Upload.render() },
    history: { title: 'Lịch sử đẩy ảnh', icon: 'history', color: '#5b6b7f', load: () => History.load() },
    settings: { title: 'Thiết lập', admin: true, icon: 'settings', color: '#985184', load: () => Settings.enter() },
    stations: { title: 'Nơi thực hiện', admin: true, icon: 'building', color: '#c0632f', load: () => Stations.load() },
    users: { title: 'Người dùng', admin: true, icon: 'users', color: '#6a5acd', load: () => Users.load() },
    license: { title: 'Bản quyền', admin: true, icon: 'shield', color: '#1c9a6c', load: () => License.load() },
    logs: { title: 'Nhật ký hệ thống', admin: true, icon: 'terminal', color: '#334155', load: () => Logs.load() },
};

const UI = {
    current: null,
    hisEnabled: null,
    isAdmin() { return Auth.user && Auth.user.role === 'ADMIN'; },
    allowed(view) { return VIEWS[view] && (!VIEWS[view].admin || this.isAdmin()); },
    defaultView() { return this.hisEnabled === false ? 'worklist' : 'hisorders'; },
    go(view, { silent = false } = {}) {
        if (!this.allowed(view)) view = this.defaultView();
        this.closeOverlays();
        document.querySelectorAll('.o-view').forEach((v) => v.classList.toggle('active', v.id === `view-${view}`));
        document.querySelectorAll('.o-menu-item[data-menu]').forEach((b) => b.classList.toggle('active', b.dataset.menu.split(' ').includes(view)));
        this.current = view;
        if (location.hash !== `#${view}`) history.pushState(null, '', `#${view}`);
        document.title = `${VIEWS[view].title} — DICOM Gateway`;
        if (!silent && VIEWS[view].load) VIEWS[view].load();
        window.scrollTo(0, 0);
    },
    dropdown(btn) {
        const dd = btn.closest('.o-dropdown');
        const wasOpen = dd.classList.contains('open');
        document.querySelectorAll('.o-dropdown.open').forEach((d) => d.classList.remove('open'));
        if (!wasOpen) dd.classList.add('open');
    },
    closeOverlays() {
        document.querySelectorAll('.o-dropdown.open').forEach((d) => d.classList.remove('open'));
        $('o-home').classList.remove('open');
        document.querySelectorAll('.o-navbar-apps.open').forEach((b) => b.classList.remove('open'));
        $('o-menu').classList.remove('open');
        document.querySelectorAll('.o-searchpanel.open').forEach((p) => p.classList.remove('open'));
    },
    toggleHome() {
        const home = $('o-home');
        const open = !home.classList.contains('open');
        this.closeOverlays();
        if (!open) return;
        $('o-home-grid').innerHTML = Object.entries(VIEWS).filter(([k]) => this.allowed(k)).map(([k, v]) => `
            <button class="o-app ${k === this.current ? 'active' : ''}" onclick="UI.go('${k}')" style="--app-color:${v.color}"><span class="o-app-icon">${icon(v.icon)}</span>${esc(v.title)}</button>`).join('');
        home.classList.add('open');
        document.querySelector('.o-navbar-apps:not(.o-burger)').classList.add('open');
    },
    toggleMenu() { $('o-menu').classList.toggle('open'); },
    toggleSearchPanel(id) { $(id).classList.toggle('open'); },
    toggleTheme() {
        const root = document.documentElement;
        root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
        try { localStorage.setItem('ttsg_theme', root.dataset.theme); } catch (e) { /* trình duyệt chặn lưu trữ */ }
        this.syncThemeLabel();
        if (this.current === 'dashboard') Dash.load();
    },
    syncThemeLabel() {
        const dark = document.documentElement.dataset.theme === 'dark';
        $('theme-toggle-label').textContent = dark ? 'Giao diện sáng' : 'Giao diện tối';
    },
    bindTabs(root = document) {
        root.querySelectorAll('.o-tabs[data-tabs]').forEach((tabs) => {
            tabs.querySelectorAll('.o-tab').forEach((t) => {
                t.onclick = () => {
                    tabs.querySelectorAll('.o-tab').forEach((x) => x.classList.toggle('active', x === t));
                    const container = tabs.parentElement;
                    container.querySelectorAll(':scope > .o-tab-pane').forEach((p) => p.classList.toggle('active', p.id === t.dataset.pane));
                    const hook = t.dataset.onshow && TAB_HOOKS[t.dataset.onshow];
                    if (hook) hook();
                };
            });
        });
    },
    emptyRow(cols, title, text = '', iconName = 'inbox') {
        return `<tr><td colspan="${cols}"><div class="o-empty">${icon(iconName, 'xl')}<h3>${esc(title)}</h3>${text ? `<p>${text}</p>` : ''}</div></td></tr>`;
    },
    loadingRow(cols, text = 'Đang tải…') { return `<tr><td colspan="${cols}"><div class="o-loading"><span class="o-spinner"></span> ${esc(text)}</div></td></tr>`; },
};

document.addEventListener('click', (e) => {
    if (!e.target.closest('.o-dropdown')) document.querySelectorAll('.o-dropdown.open').forEach((d) => d.classList.remove('open'));
    if (e.target.closest('.o-dropdown-item')) document.querySelectorAll('.o-dropdown.open').forEach((d) => d.classList.remove('open'));
});
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
        if ($('o-dialog-backdrop').classList.contains('open')) Dialog.close();
        else UI.closeOverlays();
    }
});
$('o-dialog-backdrop').addEventListener('mousedown', (e) => { if (e.target.id === 'o-dialog-backdrop') Dialog.close(); });
window.addEventListener('hashchange', () => { const v = location.hash.slice(1); if (v && v !== UI.current && VIEWS[v]) UI.go(v); });

// ---------------------------------------------------------------- đăng nhập / người dùng
const Auth = {
    user: null,
    async load() {
        const data = await api('/api/auth/me');
        if (!data.success || !data.user) { window.location.href = '/login'; return false; }
        this.user = data.user;
        this.render();
        return true;
    },
    allowedModalities() {
        const mods = (this.user && this.user.allowed_modalities) || [];
        return UI.isAdmin() || mods.includes('*') ? null : mods;
    },
    render() {
        const u = this.user;
        const isStation = !!u.is_station;
        const name = isStation ? (u.station_name || u.full_name) : (u.full_name || u.username);
        $('user-display-name').textContent = name;
        // Người dùng: chữ cái đầu của tên (từ cuối); trạm máy: chữ cái đầu tiên. Bỏ qua ký tự như "(".
        const words = (name || '').split(/\s+/).filter((w) => /[A-Za-zÀ-ỹ0-9]/.test(w));
        const word = (isStation ? words[0] : words[words.length - 1]) || '?';
        $('user-avatar').textContent = (word.match(/[A-Za-zÀ-ỹ0-9]/) || ['?'])[0].toUpperCase();
        const dept = u.department ? ` · ${u.department}` : '';
        const mods = (u.allowed_modalities || []).join(', ') || 'chưa gán';
        $('user-role-badge').textContent = UI.isAdmin() ? `Quản trị viên${dept}` : isStation ? `Nơi thực hiện${dept}` : `Kỹ thuật viên${dept}`;
        $('user-scope-text').textContent = UI.isAdmin() ? 'Toàn quyền mọi modality' :
            `${u.technician_name ? `KTV trực: ${u.technician_name} · ` : ''}Modality: ${mods}`;
        $('btn-change-pwd-header').style.display = isStation ? 'none' : '';
        document.querySelectorAll('.admin-only').forEach((el) => { el.style.display = UI.isAdmin() ? '' : 'none'; });
    },
    openChangePassword() {
        Dialog.open({
            title: 'Đổi mật khẩu', size: 'sm',
            body: `<div class="o-form-row"><label for="change-pwd-old">Mật khẩu hiện tại</label><input type="password" id="change-pwd-old" class="o-input" autocomplete="current-password"></div>
                   <div class="o-form-row"><label for="change-pwd-new">Mật khẩu mới</label><input type="password" id="change-pwd-new" class="o-input" autocomplete="new-password"></div>
                   <div class="o-form-row"><label for="change-pwd-confirm">Nhập lại</label><input type="password" id="change-pwd-confirm" class="o-input" autocomplete="new-password"></div>`,
            buttons: [{ label: 'Đổi mật khẩu', primary: true, onClick: () => this.changePassword() }, { label: 'Huỷ bỏ' }],
        });
    },
    async changePassword() {
        const oldP = $('change-pwd-old').value, newP = $('change-pwd-new').value, conf = $('change-pwd-confirm').value;
        if (newP !== conf) { Notify.err('Mật khẩu xác nhận không khớp'); return false; }
        if (newP.length < 6) { Notify.err('Mật khẩu mới phải có ít nhất 6 ký tự'); return false; }
        const data = await api('/api/auth/change-password', { json: { old_password: oldP, new_password: newP } });
        Notify.result(data);
        return !!data.success;
    },
    async logout() {
        if (!(await Dialog.confirm('Đăng xuất khỏi DICOM Gateway?', { ok: 'Đăng xuất' }))) return;
        await api('/api/auth/logout', { method: 'POST' });
        window.location.href = '/login';
    },
};

const Status = {
    async poll() {
        const data = await api('/api/status');
        const ok = data && data.status === 'running';
        $('service-status-dot').classList.toggle('off', !ok);
        $('service-status-text').textContent = ok ? 'Đang chạy' : 'Mất kết nối';
        if (ok) {
            if ($('pacs-target-info')) $('pacs-target-info').textContent = data.pacs_target || 'chưa cấu hình';
            if ($('ris-target-info')) $('ris-target-info').textContent = data.ris_enabled ? 'đang bật' : 'đang tắt';
        }
    },
};

// ---------------------------------------------------------------- TỔNG QUAN
const Dash = {
    mods: [], focus: null, charts: {},
    cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); },
    async load() {
        Status.poll();
        const [data, hl7] = await Promise.all([
            api('/api/modalities/summary'),
            api(`/api/his/push-log?limit=1&counts_date=${todayISO()}`),
        ]);
        if (hl7 && hl7.success) {
            const c = hl7.counts || {};
            $('kpi-hl7-today').textContent = c.total || 0;
            $('kpi-hl7-sub').textContent = `PACS nhận ${c.PACS_OK || 0} · chờ ${c.SENT || 0} · lỗi ${(c.PACS_ERROR || 0) + (c.FAILED || 0) + (c.QUEUED || 0)}`;
        }
        if (!data.success) { Notify.err(data.message || 'Không tải được thống kê'); return; }
        this.mods = data.modalities || [];
        const s = data.summary || {};
        $('kpi-today').textContent = s.total_studies_today || 0;
        $('kpi-today-sub').textContent = `Thành công ${s.success_studies_today || 0} · chờ ${s.retrying_studies_today || 0} · lỗi ${s.failed_studies_today || 0}`;
        $('chart-kpi-success-rate').textContent = `${s.success_rate_percent ?? 100}%`;
        $('chart-kpi-active-mod').textContent = `${s.active_modalities_count || 0} / ${s.total_modalities_count || this.mods.length}`;
        this.renderCharts(s);
        this.renderKanban();
        if (this.focus) this.openFocus(this.focus);
    },
    renderCharts(s) {
        if (typeof Chart === 'undefined') {
            $('chart-mod-count-total').textContent = '(không tải được thư viện biểu đồ)';
            return;
        }
        const text = this.cssVar('--o-muted'), grid = this.cssVar('--o-border-light'), surface = this.cssVar('--o-surface');
        const labels = [], values = [], colors = [];
        this.mods.forEach((m) => {
            const v = (m.stats_today && m.stats_today.total) || 0;
            if (v > 0) { labels.push(`${m.code} · ${m.name_vi}`); values.push(v); colors.push(m.color || '#0f5aa6'); }
        });
        $('chart-mod-count-total').textContent = `Hôm nay: ${values.reduce((a, b) => a + b, 0)} ca`;
        Object.values(this.charts).forEach((c) => c.destroy());
        this.charts.mod = new Chart($('chartModalityDistribution'), {
            type: 'doughnut',
            data: { labels: labels.length ? labels : ['Chưa có ca'], datasets: [{ data: values.length ? values : [1], backgroundColor: values.length ? colors : [grid], borderColor: surface, borderWidth: 2 }] },
            options: { responsive: true, maintainAspectRatio: false, cutout: '64%',
                plugins: { legend: { display: values.length > 0, position: 'right', labels: { color: text, boxWidth: 10, font: { size: 12 } } }, tooltip: { enabled: values.length > 0 } } },
        });
        const st = [s.success_studies_today || 0, s.retrying_studies_today || 0, s.failed_studies_today || 0, s.duplicates_today || 0];
        $('chart-status-count-total').textContent = `${st.reduce((a, b) => a + b, 0)} ca`;
        this.charts.status = new Chart($('chartGatewayStatus'), {
            type: 'bar',
            data: { labels: ['Thành công', 'Chờ gửi lại', 'Lỗi', 'File trùng'],
                datasets: [{ data: st, backgroundColor: [this.cssVar('--o-success'), '#e99d00', this.cssVar('--o-danger'), this.cssVar('--o-action')], borderRadius: 3, barThickness: 18 }] },
            options: { indexAxis: 'y', responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },
                scales: { x: { grid: { color: grid }, ticks: { color: text, precision: 0 } }, y: { grid: { display: false }, ticks: { color: text } } } },
        });
    },
    renderKanban() {
        const box = $('modality-grid-container');
        if (!this.mods.length) { box.innerHTML = '<div class="o-empty"><h3>Chưa có modality</h3></div>'; return; }
        box.innerHTML = this.mods.map((m) => {
            const t = m.stats_today || { success: 0, retrying: 0, failed: 0 };
            const badge = m.status === 'ACTIVE' ? 'success' : m.status === 'WARNING' ? 'warning' : m.status === 'ERROR' ? 'danger' : '';
            return `<div class="o-card o-kanban-card ${this.focus === m.code ? 'selected' : ''}" style="--mod-color:${esc(m.color || '#0f5aa6')}" onclick="Dash.openFocus('${esc(m.code)}')">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                    <span class="title">${esc(m.name_vi)}</span><span class="o-tag">${esc(m.code)}</span></div>
                <div class="o-small o-muted">${esc(m.sop_name || '')}</div>
                <div class="stats"><span><b class="o-text-success">${t.success}</b>thành công</span><span><b class="o-text-warning">${t.retrying}</b>chờ</span><span><b class="o-text-danger">${t.failed}</b>lỗi</span></div>
                <div class="o-small o-muted">${m.last_activity ? `Gần nhất: ${esc(fmtRelative(m.last_activity))}` : 'Chưa có ca hôm nay'} ${badge ? `<span class="o-badge ${badge}" style="float:right">${esc(m.status)}</span>` : ''}</div>
                <div class="foot">
                    <button class="o-btn o-btn-link o-btn-sm" onclick="event.stopPropagation();Dash.toWorklist('${esc(m.code)}')">Worklist</button>
                    <button class="o-btn o-btn-link o-btn-sm" onclick="event.stopPropagation();Dash.toUpload('${esc(m.code)}')">Đẩy ca</button>
                </div></div>`;
        }).join('');
    },
    async openFocus(code) {
        const m = this.mods.find((x) => x.code === code);
        if (!m) return;
        this.focus = code;
        this.renderKanban();
        $('modality-focus-panel').classList.remove('o-hidden');
        $('focus-mod-title').innerHTML = `${esc(m.name_vi)} <span class="o-tag">${esc(m.code)}</span>`;
        const folders = (m.watch_folders || []).join(', ') || 'chưa gán thư mục (nhận qua Client Agent / Web)';
        $('focus-mod-desc').textContent = `SOP Class: ${m.sop_name} (${m.sop_class}) · Thư mục: ${folders}`;
        $('focus-btn-worklist').onclick = () => this.toWorklist(code);
        $('focus-btn-upload').onclick = () => this.toUpload(code);
        const tbody = $('focus-studies-body');
        tbody.innerHTML = UI.loadingRow(6);
        const data = await api('/api/studies?status=ALL');
        const rows = (data.studies || []).filter((s) => (s.modality || '').toUpperCase() === code).slice(0, 8);
        tbody.innerHTML = rows.length ? rows.map((s) => `<tr><td class="o-nowrap">${fmtDT(s.created_at)}</td><td>${esc(s.patient_id)}</td><td>${esc(s.patient_name)}</td>
            <td>${esc(s.accession_number)}</td><td><div class="o-ellipsis">${esc(s.study_description || m.default_service || '')}</div></td><td>${History.badge(s.status)}</td></tr>`).join('')
            : UI.emptyRow(6, `Chưa có ca ${code}`);
    },
    closeFocus() { this.focus = null; $('modality-focus-panel').classList.add('o-hidden'); this.renderKanban(); },
    toWorklist(code) { UI.go('worklist', { silent: true }); $('wl-search-modality').value = code; Worklist.load(); },
    toUpload(code) { UI.go('upload'); $('manual-modality').value = code; },
    async retryAll() {
        const data = await api('/api/retry-now', { method: 'POST' });
        Notify.result(data);
        setTimeout(() => this.load(), 1500);
    },
};

// ---------------------------------------------------------------- CHUYỂN PACS (chỉ định HIS)
const GW_STATUS = {
    '': ['', 'Chưa gửi'],
    QUEUED: ['warning', 'Chờ gửi lại'],
    SENT: ['info', 'Đã gửi'],
    PACS_OK: ['success', 'PACS đã nhận'],
    PACS_ERROR: ['danger', 'PACS báo lỗi'],
    FAILED: ['danger', 'Gửi thất bại'],
    CANCELLED: ['', 'Đã huỷ'],
};
const HIS_FILTERS = [
    ['ALL', 'Tất cả', () => true],
    ['NOT_SENT_ANY', 'Chưa chuyển', (it) => !it.gw_delivered && !it.his_sent],
    ['GW_NOT_SENT', 'Gateway chưa gửi', (it) => !it.gw_delivered],
    ['GW_SENT', 'Gateway đã gửi', (it) => it.gw_delivered],
    ['GW_ERROR', 'Lỗi / chờ gửi lại', (it) => ['QUEUED', 'FAILED', 'PACS_ERROR'].includes(it.gw_status)],
    ['HIS_SENT', 'HIS đã gửi', (it) => it.his_sent],
    ['HAS_RESULT', 'Đã có kết quả', (it) => it.his_has_result],
    ['NO_DICOM', 'Chưa có ảnh DICOM', (it) => !it.dicom_done],
    ['HAS_DICOM', 'Đã có ảnh DICOM', (it) => it.dicom_done],
];

const His = {
    items: [], view: [], selected: new Set(), status: 'ALL', group: '', sort: { key: 'requested_at', dir: -1 },
    catalogs: null, pushEnabled: false, formIndex: -1, loaded: false, loading: false,
    gwBadge(it) {
        const [cls, label] = GW_STATUS[it.gw_status || ''] || ['', it.gw_status];
        if (!it.gw_status) return '<span class="o-muted">—</span>';
        const count = it.gw_count > 1 ? ` ×${it.gw_count}` : '';
        const title = [it.gw_sent_at ? `Lần cuối: ${fmtDT(it.gw_sent_at, true)}` : '', it.gw_sent_by ? `bởi ${it.gw_sent_by}` : '', it.gw_error].filter(Boolean).join(' — ');
        return `<span class="o-badge ${cls}" title="${esc(title)}">${esc(label)}${count}</span>`;
    },
    hisBadge(it) {
        if (it.his_has_result) return '<span class="o-badge success" title="HIS đã có kết quả từ PACS">Có KQ</span>';
        if (it.his_sent) return `<span class="o-badge info" title="GoiPACS = ${esc(it.his_goi_pacs)}">Đã gửi</span>`;
        return '<span class="o-badge">Chưa gửi</span>';
    },
    async loadCatalogs() {
        const data = await api('/api/his/catalogs');
        if (data.code === 'HIS_DISABLED') { UI.hisEnabled = false; return data; }
        UI.hisEnabled = data.success !== false || UI.hisEnabled;
        if (data.success) {
            this.catalogs = data;
            const sel = $('his-department');
            const cur = sel.value;
            sel.innerHTML = '<option value="">Tất cả khoa thực hiện</option>' +
                (data.departments || []).map((d) => `<option value="${esc(d.id)}">${esc(d.name)}</option>`).join('');
            sel.value = cur;
        }
        return data;
    },
    async enter() {
        if (!$('his-date-from').value) { $('his-date-from').value = todayISO(); $('his-date-to').value = todayISO(); }
        if (!this.catalogs) {
            const cat = await this.loadCatalogs();
            if (cat.code === 'HIS_DISABLED') { this.renderDisabled(cat.message); return; }
            if (!cat.success) Notify.err(cat.message || 'Không tải được danh mục HIS');
        }
        if (!this.loaded) this.load(); else this.render();
    },
    renderDisabled(msg) {
        $('his-sp-status').innerHTML = ''; $('his-sp-groups').innerHTML = '';
        $('his-tbody').innerHTML = UI.emptyRow(12, 'Tích hợp HIS đang tắt',
            `${esc(msg || '')}<br>${UI.isAdmin() ? 'Bật tại <a onclick="UI.go(\'settings\')">Cấu hình › Thiết lập › HIS &amp; HL7</a>.' : 'Liên hệ quản trị viên để bật tích hợp HIS.'}`, 'db');
    },
    async load() {
        if (this.loading) return;
        const from = $('his-date-from').value, to = $('his-date-to').value || from;
        if (!from) { Notify.warn('Chọn "Từ ngày"'); return; }
        const p = new URLSearchParams({ date_from: from, date_to: to, status: 'ALL' });
        if ($('his-department').value) p.set('department_id', $('his-department').value);
        if ($('his-keyword').value.trim()) p.set('keyword', $('his-keyword').value.trim());
        this.loading = true;
        $('his-tbody').innerHTML = UI.loadingRow(12, 'Đang đọc chỉ định từ HIS…');
        const data = await api('/api/his/orders?' + p.toString());
        this.loading = false;
        if (data.code === 'HIS_DISABLED') { UI.hisEnabled = false; this.renderDisabled(data.message); return; }
        if (!data.success) {
            this.items = [];
            $('his-tbody').innerHTML = UI.emptyRow(12, 'Không đọc được dữ liệu HIS', esc(data.message || ''), 'alert');
            this.renderPanel();
            return;
        }
        UI.hisEnabled = true;
        this.loaded = true;
        this.items = data.items || [];
        this.pushEnabled = !!data.push_enabled;
        const ids = new Set(this.items.map((it) => it.clsyeucau_id));
        this.selected.forEach((id) => { if (!ids.has(id)) this.selected.delete(id); });
        const alert = $('his-alert');
        const msgs = [];
        if (data.truncated) msgs.push(`<div class="o-alert warning">${icon('alert')}<div>${esc(data.message)}</div></div>`);
        if (!this.pushEnabled) msgs.push(`<div class="o-alert">${icon('info')}<div>Chức năng đẩy HL7 lên PACS đang tắt — chỉ xem danh sách.${UI.isAdmin() ? ' Bật tại <a onclick="UI.go(\'settings\')">Thiết lập › HIS &amp; HL7</a>.' : ''}</div></div>`);
        alert.innerHTML = msgs.join('<div style="height:6px"></div>');
        alert.classList.toggle('o-hidden', !msgs.length);
        this.render();
    },
    filtered() {
        const pred = (HIS_FILTERS.find((f) => f[0] === this.status) || HIS_FILTERS[0])[2];
        let rows = this.items.filter((it) => pred(it) && (!this.group || it.group_code === this.group));
        const { key, dir } = this.sort;
        rows = rows.slice().sort((a, b) => {
            const x = a[key] ?? '', y = b[key] ?? '';
            return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), 'vi')) * dir;
        });
        return rows;
    },
    renderPanel() {
        $('his-sp-status').innerHTML = HIS_FILTERS.map(([k, label, pred]) => `
            <button class="o-sp-item ${this.status === k ? 'active' : ''}" onclick="His.setStatus('${k}')"><span class="name">${esc(label)}</span><span class="count">${this.items.filter(pred).length}</span></button>`).join('');
        const groups = new Map();
        this.items.forEach((it) => {
            const g = groups.get(it.group_code) || { name: it.group_name, modality: it.modality, n: 0 };
            g.n++; groups.set(it.group_code, g);
        });
        $('his-sp-groups').innerHTML = `<button class="o-sp-item ${!this.group ? 'active' : ''}" onclick="His.setGroup('')"><span class="name">Tất cả</span><span class="count">${this.items.length}</span></button>` +
            [...groups.entries()].sort((a, b) => b[1].n - a[1].n).map(([code, g]) => `
            <button class="o-sp-item ${this.group === code ? 'active' : ''}" onclick="His.setGroup('${esc(code)}')" title="${esc(code)} — ${esc(g.name)}">
                <span class="name">${esc(g.name || code)}</span>${g.modality ? `<span class="o-tag gray">${esc(g.modality)}</span>` : ''}<span class="count">${g.n}</span></button>`).join('');
    },
    renderFacets() {
        const facets = [];
        if (this.status !== 'ALL') facets.push(['Trạng thái', HIS_FILTERS.find((f) => f[0] === this.status)[1], "His.setStatus('ALL')"]);
        if (this.group) {
            const it = this.items.find((x) => x.group_code === this.group);
            facets.push(['Nhóm', it ? it.group_name : this.group, "His.setGroup('')"]);
        }
        $('his-facets').innerHTML = facets.map(([l, v, clear]) => `<span class="o-facet"><span class="lbl">${esc(l)}</span><span class="val">${esc(v)}</span><button onclick="${clear}" title="Bỏ lọc">×</button></span>`).join('');
    },
    render() {
        this.renderPanel();
        this.renderFacets();
        this.view = this.filtered();
        document.querySelectorAll('#his-table th.sortable').forEach((th) => {
            const on = th.dataset.sort === this.sort.key;
            th.innerHTML = th.textContent.replace(/[▲▼]/g, '').trim() + (on ? `<span class="sort">${this.sort.dir > 0 ? '▲' : '▼'}</span>` : '');
            th.onclick = () => { this.sort = { key: th.dataset.sort, dir: on ? -this.sort.dir : 1 }; this.render(); };
        });
        $('his-pager').textContent = this.view.length === this.items.length ? `${this.items.length} chỉ định` : `${this.view.length} / ${this.items.length} chỉ định`;
        const tbody = $('his-tbody');
        if (!this.view.length) {
            tbody.innerHTML = UI.emptyRow(12, this.items.length ? 'Không có chỉ định khớp bộ lọc' : 'Không có chỉ định trong khoảng ngày này',
                'Đổi khoảng ngày, khoa thực hiện hoặc bộ lọc bên trái.');
        } else {
            tbody.innerHTML = this.view.map((it, i) => `
                <tr class="o-clickable ${this.selected.has(it.clsyeucau_id) ? 'selected' : ''}" data-i="${i}">
                    <td class="o-col-check" onclick="event.stopPropagation()"><input type="checkbox" ${this.selected.has(it.clsyeucau_id) ? 'checked' : ''} onchange="His.toggle(${it.clsyeucau_id}, this.checked)"></td>
                    <td class="o-num o-strong">${it.clsyeucau_id}<span class="o-sub">${esc(it.so_phieu)}</span></td>
                    <td class="o-num">${esc(it.patient_id)}</td>
                    <td><span class="o-strong">${esc(it.patient_name)}</span><span class="o-sub">${it.birth_date ? fmtDate(it.birth_date) : esc(it.birth_year || '')} · ${it.sex === 'M' ? 'Nam' : 'Nữ'}${it.inpatient ? ' · Nội trú' : ''}</span></td>
                    <td><div class="o-ellipsis" title="${esc(it.service_name)}">${esc(it.service_name)}</div><span class="o-sub">${esc(it.group_name)}</span></td>
                    <td>${it.modality ? `<span class="o-tag">${esc(it.modality)}</span>` : '<span class="o-muted" title="Nhóm dịch vụ chưa gán modality">—</span>'}</td>
                    <td><div class="o-ellipsis" style="max-width:180px" title="${esc(it.requesting_department)}">${esc(it.requesting_department)}</div><span class="o-sub">${esc(it.doctor)}</span></td>
                    <td class="o-nowrap o-num">${fmtDT(it.requested_at)}</td>
                    <td>${this.hisBadge(it)}</td>
                    <td>${this.gwBadge(it)}</td>
                    <td>${it.dicom_done ? `<span class="o-text-success" title="Đã có ảnh DICOM ${esc(fmtDT(it.dicom_at))}">${icon('check')}</span>` : '<span class="o-muted">—</span>'}</td>
                    <td class="o-col-actions" onclick="event.stopPropagation()">
                        <button class="o-btn o-btn-link o-btn-sm" onclick="His.performCls(${i})" title="Đính kèm ảnh/PDF kết quả cho chỉ định này">${icon('steth', 'xs')}CLS</button>
                    </td>
                </tr>`).join('');
            tbody.querySelectorAll('tr[data-i]').forEach((tr) => { tr.onclick = () => this.openForm(+tr.dataset.i); });
        }
        this.syncSelection();
    },
    setStatus(k) { this.status = k; this.render(); },
    setGroup(g) { this.group = g; this.render(); },
    toggle(id, on) { on ? this.selected.add(id) : this.selected.delete(id); this.render(); },
    toggleAll(on) { this.view.forEach((it) => (on ? this.selected.add(it.clsyeucau_id) : this.selected.delete(it.clsyeucau_id))); this.render(); },
    clearSelection() { this.selected.clear(); this.render(); },
    syncSelection() {
        const n = this.selected.size;
        $('his-selection-info').classList.toggle('o-hidden', !n);
        $('his-selection-count').textContent = n;
        $('his-btn-push').disabled = !n || !this.pushEnabled;
        $('his-btn-push').title = this.pushEnabled ? '' : 'Chức năng đẩy HL7 đang tắt';
        const all = $('his-check-all');
        const inView = this.view.filter((it) => this.selected.has(it.clsyeucau_id)).length;
        all.checked = !!this.view.length && inView === this.view.length;
        all.indeterminate = inView > 0 && inView < this.view.length;
    },
    pushSelected() {
        const items = this.items.filter((it) => this.selected.has(it.clsyeucau_id));
        if (items.length) this.confirmPush(items);
    },
    confirmPush(items) {
        const hisSent = items.filter((it) => it.his_sent).length;
        const gwSent = items.filter((it) => it.gw_delivered).length;
        const noMod = items.filter((it) => !it.modality).length;
        const pending = items.filter((it) => it.gw_status === 'QUEUED').length;
        const warn = [];
        if (hisSent) warn.push(`<li><b>${hisSent}</b> chỉ định HIS đã gửi PACS trước đó — PACS sẽ nhận thêm một bản (bình thường, PACS chấp nhận trùng).</li>`);
        if (gwSent) warn.push(`<li><b>${gwSent}</b> chỉ định Gateway đã gửi — lần này gửi bản cập nhật (XO) nếu chọn "Tự động".</li>`);
        if (noMod) warn.push(`<li><b>${noMod}</b> chỉ định thuộc nhóm chưa gán modality — OBR-24 sẽ để trống như HIS.</li>`);
        if (pending) warn.push(`<li><b>${pending}</b> chỉ định đang chờ tự gửi lại — sẽ bị bỏ qua (xem Nhật ký HL7).</li>`);
        Dialog.open({
            title: `Chuyển ${items.length} chỉ định sang PACS`,
            body: `<p style="margin-bottom:10px">Gateway dựng bản tin HL7 ORM^O01 từ dữ liệu HIS (chỉ đọc) và đặt lên FTP PACS. Mỗi file sẽ tạo/cập nhật chỉ định trên PACS.</p>
                ${warn.length ? `<div class="o-alert warning" style="margin-bottom:12px">${icon('alert')}<ul style="margin-left:16px">${warn.join('')}</ul></div>` : ''}
                <div class="o-form-row"><label for="push-order-control">Loại bản tin</label>
                    <select id="push-order-control" class="o-input"><option value="AUTO">Tự động (NW lần đầu, XO khi gửi lại)</option><option value="NW">NW — chỉ định mới</option><option value="XO">XO — cập nhật chỉ định</option></select></div>
                <div class="o-list-card" style="max-height:220px"><table class="o-list"><thead><tr><th>ID</th><th>Bệnh nhân</th><th>Dịch vụ</th><th>Modality</th><th>Gateway</th></tr></thead><tbody>
                ${items.slice(0, 100).map((it) => `<tr><td class="o-num">${it.clsyeucau_id}</td><td>${esc(it.patient_name)}</td><td><div class="o-ellipsis">${esc(it.service_name)}</div></td><td>${esc(it.modality || '—')}</td><td>${this.gwBadge(it)}</td></tr>`).join('')}
                ${items.length > 100 ? `<tr><td colspan="5" class="o-muted">… và ${items.length - 100} chỉ định khác</td></tr>` : ''}</tbody></table></div>`,
            buttons: [
                { html: `${icon('send')} Chuyển dữ liệu`, primary: true, onClick: async () => {
                    const data = await this.doPush(items.map((it) => it.clsyeucau_id), $('push-order-control').value);
                    if (data) setTimeout(() => this.showPushResults(data), 0);  // sau khi dialog xác nhận đã đóng
                } },
                { label: 'Huỷ bỏ' },
            ],
        });
    },
    async doPush(ids, control) {
        const data = await api('/api/his/push', { json: { ids, order_control: control } });
        if (!data.results) { Notify.err(data.message || 'Không đẩy được'); return null; }
        const okIds = data.results.filter((r) => r.success).map((r) => r.clsyeucau_id);
        okIds.forEach((id) => this.selected.delete(id));
        await this.load();
        if (this.formIndex >= 0) {
            const idx = this.view.findIndex((it) => it.clsyeucau_id === this._formId);
            if (idx >= 0) this.formIndex = idx;
            this.refreshForm();
        }
        return data;
    },
    showPushResults(data) {
        const rows = data.results.map((r) => `<tr><td class="o-num">${esc(r.clsyeucau_id)}</td>
            <td>${r.success ? '<span class="o-badge success">Đã gửi</span>' : r.status === 'QUEUED' ? '<span class="o-badge warning">Chờ gửi lại</span>' : '<span class="o-badge danger">Lỗi</span>'}</td>
            <td>${esc(r.order_control || '')}</td><td class="o-num">${esc(r.message_id || '')}</td><td>${esc(r.message)}</td></tr>`).join('');
        Dialog.open({
            title: 'Kết quả chuyển dữ liệu', size: 'lg',
            body: `<div class="o-alert ${data.success ? 'success' : data.partial ? 'warning' : 'danger'}" style="margin-bottom:12px">${icon(data.success ? 'check' : 'alert')}<div>${esc(data.message)}</div></div>
                <div class="o-list-card"><table class="o-list"><thead><tr><th>ID</th><th>Kết quả</th><th>Loại</th><th>MSH-10</th><th>Chi tiết</th></tr></thead><tbody>${rows}</tbody></table></div>
                <p class="o-small o-muted" style="margin-top:8px">PACS xử lý file trong vài giây; trạng thái "PACS đã nhận / PACS báo lỗi" được cập nhật tự động trong Nhật ký HL7.</p>`,
            buttons: [{ label: 'Đóng', primary: true }, { label: 'Mở nhật ký HL7', onClick: () => UI.go('hl7log') }],
        });
    },
    performCls(i) {
        const it = this.view[i];
        if (!it) return;
        Upload.prefill({
            patient_id: it.patient_id, patient_name: it.patient_name, accession_number: String(it.clsyeucau_id),
            study_date: it.request_date, study_description: it.service_name, modality: it.modality,
            completed: it.dicom_done, completed_at: it.dicom_at, source: 'Chuyển PACS',
        }, 'hisorders');
    },
    // ---- form view
    openForm(i) {
        this.formIndex = i;
        $('his-list-pane').style.display = 'none';
        $('his-form-pane').classList.remove('o-hidden');
        $('his-form-pane').style.display = 'flex';
        this.refreshForm();
    },
    backToList() {
        this.formIndex = -1;
        $('his-form-pane').classList.add('o-hidden');
        $('his-list-pane').style.display = 'flex';
        this.render();
    },
    step(d) {
        if (!this.view.length) return;
        this.formIndex = (this.formIndex + d + this.view.length) % this.view.length;
        this.refreshForm();
    },
    refreshForm() {
        const it = this.view[this.formIndex] || this.items.find((x) => x.clsyeucau_id === (this._formId || 0));
        if (!it) { this.backToList(); return; }
        this._formId = it.clsyeucau_id;
        $('his-form-crumb').textContent = `${it.clsyeucau_id} — ${it.patient_name}`;
        $('his-form-pos').textContent = `${this.formIndex + 1} / ${this.view.length}`;
        const st = it.gw_status;
        const steps = [
            ['Chưa chuyển', !it.gw_delivered && !it.his_sent],
            ['Đã gửi PACS', st === 'SENT' || (!it.gw_delivered && it.his_sent && !it.his_has_result)],
            [st === 'PACS_ERROR' ? 'PACS báo lỗi' : 'PACS đã nhận', st === 'PACS_OK' || st === 'PACS_ERROR'],
            ['Có kết quả', it.his_has_result],
        ];
        let cur = steps.map((s) => s[1]).lastIndexOf(true);
        if (cur < 0) cur = 0;
        const ribbon = it.his_has_result ? '<span class="o-ribbon success">Có kết quả</span>' : st === 'PACS_ERROR' ? '<span class="o-ribbon danger">PACS báo lỗi</span>'
            : st === 'QUEUED' ? '<span class="o-ribbon warning">Chờ gửi lại</span>' : it.gw_delivered ? '<span class="o-ribbon info">Đã gửi PACS</span>' : '';
        const val = (v) => (v === '' || v === null || v === undefined) ? '<span class="o-muted">—</span>' : esc(v);
        $('his-form-body').innerHTML = `
            <div class="o-statusbar">
                <div class="o-statusbar-buttons">
                    <button class="o-btn o-btn-primary" ${this.pushEnabled ? '' : 'disabled title="Chức năng đẩy HL7 đang tắt"'} onclick="His.confirmPush([His.view[His.formIndex]])">${icon('send')}${it.gw_delivered ? 'Gửi lại (XO)' : 'Chuyển dữ liệu'}</button>
                    <button class="o-btn o-btn-secondary" onclick="His.performCls(His.formIndex)">${icon('steth')}Thực hiện CLS</button>
                    <button class="o-btn o-btn-secondary" onclick="His.showTab('his-tab-hl7')">${icon('file')}Xem HL7</button>
                </div>
                <div class="o-arrow-steps">${steps.map((s, k) => `<span class="${k === cur ? (st === 'PACS_ERROR' && k === 2 ? 'bad' : 'current') : k < cur ? 'done' : ''}">${esc(s[0])}</span>`).join('')}</div>
            </div>
            <div class="o-sheet">
                <div class="o-sheet-title"><div><div class="o-label-top">Chỉ định #${it.clsyeucau_id} · Số phiếu ${esc(it.so_phieu)}</div><h1>${esc(it.patient_name)}</h1>
                    <div class="o-muted">${esc(it.service_name)}</div></div>${ribbon}</div>
                <div class="o-groups">
                    <div class="o-group"><div class="o-group-title">Bệnh nhân</div>
                        <span class="o-label">Mã y tế</span><span class="o-value o-num">${val(it.patient_id)}</span>
                        <span class="o-label">Ngày sinh</span><span class="o-value">${it.birth_date ? fmtDate(it.birth_date) : val(it.birth_year)}</span>
                        <span class="o-label">Giới tính</span><span class="o-value">${it.sex === 'M' ? 'Nam' : 'Nữ'}</span>
                        <span class="o-label">Đối tượng</span><span class="o-value">${it.inpatient ? 'Nội trú' : 'Ngoại trú'}</span>
                        <span class="o-label">Địa chỉ</span><span class="o-value">${val(it.address)}</span>
                    </div>
                    <div class="o-group"><div class="o-group-title">Chỉ định</div>
                        <span class="o-label">Thời gian chỉ định</span><span class="o-value">${fmtDT(it.requested_at, true)}</span>
                        <span class="o-label">Dịch vụ</span><span class="o-value">${val(it.service_name)} <span class="o-muted">(${esc(it.service_code)})</span></span>
                        <span class="o-label">Nhóm / Modality</span><span class="o-value">${val(it.group_name)} ${it.modality ? `<span class="o-tag">${esc(it.modality)}</span>` : '<span class="o-badge warning">chưa gán modality</span>'}</span>
                        <span class="o-label">Nơi chỉ định</span><span class="o-value">${val(it.requesting_department)}</span>
                        <span class="o-label">Nơi thực hiện</span><span class="o-value">${val(it.performing_department)}</span>
                        <span class="o-label">Bác sĩ</span><span class="o-value">${val(it.doctor)}</span>
                    </div>
                </div>
                <div class="o-notebook">
                    <div class="o-tabs" data-tabs="his">
                        <button class="o-tab active" data-pane="his-tab-status">Trạng thái</button>
                        <button class="o-tab" data-pane="his-tab-hl7" data-onshow="His.loadPreview">Bản tin HL7</button>
                        <button class="o-tab" data-pane="his-tab-log" data-onshow="His.loadLog">Lịch sử đẩy <span class="o-badge">${it.gw_count || 0}</span></button>
                    </div>
                    <div class="o-tab-pane active" id="his-tab-status">
                        <div class="o-groups three">
                            <div class="o-card o-card-body"><div class="o-small o-muted">HIS (tham khảo, chỉ đọc)</div><div style="margin:4px 0">${this.hisBadge(it)}</div>
                                <div class="o-small o-muted">GoiPACS = <code>${esc(it.his_goi_pacs || 'NULL')}</code></div></div>
                            <div class="o-card o-card-body"><div class="o-small o-muted">Gateway → PACS</div><div style="margin:4px 0">${this.gwBadge(it)}</div>
                                <div class="o-small o-muted">${it.gw_sent_at ? `${fmtDT(it.gw_sent_at, true)} · ${esc(it.gw_sent_by || '')}` : 'Chưa gửi lần nào'}</div>
                                ${it.gw_error ? `<div class="o-small o-text-danger" style="margin-top:4px">${esc(it.gw_error)}</div>` : ''}</div>
                            <div class="o-card o-card-body"><div class="o-small o-muted">Ảnh DICOM (Accession = ID)</div><div style="margin:4px 0">${it.dicom_done ? '<span class="o-badge success">Đã đẩy ảnh</span>' : '<span class="o-badge">Chưa có ảnh</span>'}</div>
                                <div class="o-small o-muted">${it.dicom_at ? fmtDT(it.dicom_at, true) : 'Bấm "Thực hiện CLS" để đính kèm kết quả'}</div></div>
                        </div>
                    </div>
                    <div class="o-tab-pane" id="his-tab-hl7"><div class="o-loading"><span class="o-spinner"></span></div></div>
                    <div class="o-tab-pane" id="his-tab-log"><div class="o-loading"><span class="o-spinner"></span></div></div>
                </div>
            </div>`;
        UI.bindTabs($('his-form-body'));
    },
    showTab(paneId) { const t = document.querySelector(`#his-form-body .o-tab[data-pane="${paneId}"]`); if (t) t.click(); },
    async loadPreview() {
        const it = this.view[this.formIndex];
        const pane = $('his-tab-hl7');
        const data = await api(`/api/his/hl7-preview?id=${it.clsyeucau_id}`);
        if (!data.success) { pane.innerHTML = `<div class="o-alert danger">${icon('alert')}<div>${esc(data.message)}</div></div>`; return; }
        pane.innerHTML = `<p class="o-small o-muted" style="margin-bottom:8px">Bản xem trước — <b>${esc(data.order_control)}</b>, tên file <code>${esc(data.file_name)}</code>, MSH-10 dự kiến <code>${esc(data.message_id)}</code> (chưa cấp, chưa gửi).
            Dữ liệu đọc trực tiếp từ HIS tại thời điểm này; ký tự xuống dòng trong chẩn đoán đã được lọc.</p><div class="o-hl7">${hl7Html(data.segments)}</div>`;
    },
    async loadLog() {
        const it = this.view[this.formIndex];
        const pane = $('his-tab-log');
        const data = await api(`/api/his/push-log?clsyeucau_id=${it.clsyeucau_id}`);
        const rows = data.items || [];
        pane.innerHTML = rows.length ? `<div class="o-list-card"><table class="o-list"><thead><tr><th>Thời gian</th><th>Loại</th><th class="r">MSH-10</th><th>Trạng thái</th><th>Người gửi</th><th>Ghi chú</th><th></th></tr></thead><tbody>
            ${rows.map((r) => Hl7Log.row(r, true)).join('')}</tbody></table></div>` : '<div class="o-empty"><h3>Gateway chưa gửi chỉ định này</h3></div>';
    },
};
const TAB_HOOKS = { 'His.loadPreview': () => His.loadPreview(), 'His.loadLog': () => His.loadLog() };
$('his-keyword').addEventListener('keydown', (e) => { if (e.key === 'Enter') His.load(); });
['his-date-from', 'his-date-to', 'his-department'].forEach((id) => $(id).addEventListener('change', () => {
    if (id === 'his-date-from' && $('his-date-to').value < $('his-date-from').value) $('his-date-to').value = $('his-date-from').value;
    His.load();
}));

// ---------------------------------------------------------------- NHẬT KÝ HL7
const HL7_FILTERS = [['ALL', 'Tất cả'], ['SENT', 'Đã gửi (chờ PACS)'], ['PACS_OK', 'PACS đã nhận'], ['PACS_ERROR', 'PACS báo lỗi'], ['QUEUED', 'Chờ gửi lại'], ['FAILED', 'Gửi thất bại'], ['CANCELLED', 'Đã huỷ']];
const Hl7Log = {
    status: 'ALL', items: [], counts: {},
    enter() {
        if (!$('hl7-date-from').value) { $('hl7-date-from').value = addDaysISO(todayISO(), -7); $('hl7-date-to').value = todayISO(); }
        this.load();
    },
    badge(status) { const [cls, label] = GW_STATUS[status] || ['', status]; return `<span class="o-badge ${cls}">${esc(label)}</span>`; },
    row(r, compact = false) {
        const note = r.pacs_error || r.last_error || (r.status === 'QUEUED' && r.next_attempt_at ? `Thử lại lúc ${fmtDT(r.next_attempt_at, true)}` : '');
        const actions = [`<button class="o-btn o-btn-link o-btn-sm" onclick="Hl7Log.viewFile(${r.id})" title="Xem file HL7 đã gửi">${icon('file', 'xs')}</button>`];
        if (['QUEUED', 'FAILED'].includes(r.status)) {
            actions.push(`<button class="o-btn o-btn-link o-btn-sm" onclick="Hl7Log.resend(${r.id})">Gửi lại</button>`);
            actions.push(`<button class="o-btn o-btn-link o-btn-sm o-btn-danger" onclick="Hl7Log.cancel(${r.id})">Huỷ</button>`);
        }
        return `<tr>
            <td class="o-nowrap o-num">${fmtDT(r.sent_at || r.created_at, true)}</td>
            ${compact ? '' : `<td class="o-num"><a onclick="Hl7Log.openOrder(${r.clsyeucau_id})" title="Lọc chỉ định này">${r.clsyeucau_id}</a></td>
            <td><span class="o-strong">${esc(r.patient_name)}</span><span class="o-sub">${esc(r.patient_id)}</span></td>
            <td><div class="o-ellipsis">${esc(r.service_name)}</div></td><td>${r.modality ? `<span class="o-tag">${esc(r.modality)}</span>` : '—'}</td>`}
            <td><span class="o-tag ${r.order_control === 'XO' ? 'teal' : 'gray'}">${esc(r.order_control)}</span></td>
            <td class="r o-num">${r.message_id}</td>
            <td>${this.badge(r.status)}${r.attempts > 1 ? `<span class="o-sub">${r.attempts} lần thử</span>` : ''}</td>
            <td><div class="o-ellipsis" style="max-width:160px" title="${esc(r.sent_by)}">${esc(r.sent_by)}</div></td>
            <td><div class="o-ellipsis ${r.pacs_error || r.status === 'FAILED' ? 'o-text-danger' : 'o-muted'}" style="max-width:260px" title="${esc(note)}">${esc(note)}</div></td>
            <td class="o-col-actions">${actions.join('')}</td></tr>`;
    },
    async load() {
        const p = new URLSearchParams({ status: this.status, limit: 1000 });
        if ($('hl7-date-from').value) p.set('date_from', $('hl7-date-from').value);
        if ($('hl7-date-to').value) p.set('date_to', $('hl7-date-to').value);
        if ($('hl7-keyword').value.trim()) p.set('keyword', $('hl7-keyword').value.trim());
        $('hl7-tbody').innerHTML = UI.loadingRow(11);
        const data = await api('/api/his/push-log?' + p.toString());
        if (!data.success) { $('hl7-tbody').innerHTML = UI.emptyRow(11, 'Không tải được nhật ký', esc(data.message)); return; }
        this.items = data.items || [];
        this.counts = data.counts || {};
        $('hl7-sp-status').innerHTML = HL7_FILTERS.map(([k, label]) => `<button class="o-sp-item ${this.status === k ? 'active' : ''}" onclick="Hl7Log.setStatus('${k}')">
            <span class="name">${esc(label)}</span><span class="count">${k === 'ALL' ? (this.counts.total || 0) : (this.counts[k] || 0)}</span></button>`).join('') +
            '<p class="o-small o-muted" style="padding:8px">Số đếm tính trên toàn bộ nhật ký; danh sách lọc theo khoảng ngày.</p>';
        $('hl7-pager').textContent = `${this.items.length} lần đẩy`;
        $('hl7-tbody').innerHTML = this.items.length ? this.items.map((r) => this.row(r)).join('')
            : UI.emptyRow(11, 'Chưa có lần đẩy nào', 'Chọn chỉ định ở màn hình <a onclick="UI.go(\'hisorders\')">Chuyển PACS</a> rồi bấm "Chuyển dữ liệu".');
    },
    setStatus(k) { this.status = k; this.load(); },
    openOrder(cid) { $('hl7-keyword').value = String(cid); this.load(); },
    async viewFile(id) {
        const data = await api(`/api/his/push-log/${id}/file`);
        if (!data.success) { Notify.err(data.message); return; }
        const r = data.item;
        Dialog.open({
            title: r.file_name, size: 'lg',
            body: `<dl class="o-kv" style="margin-bottom:10px"><dt>Trạng thái</dt><dd>${this.badge(r.status)}</dd><dt>Gửi lúc</dt><dd>${fmtDT(r.sent_at || r.created_at, true)} · ${esc(r.sent_by)}</dd>
                ${r.ack_at ? `<dt>PACS phản hồi</dt><dd>${fmtDT(r.ack_at, true)}</dd>` : ''}${r.pacs_error ? `<dt>Lỗi PACS</dt><dd class="o-text-danger">${esc(r.pacs_error)}</dd>` : ''}
                ${r.last_error ? `<dt>Ghi chú</dt><dd>${esc(r.last_error)}</dd>` : ''}</dl><div class="o-hl7">${hl7Html(data.segments)}</div>`,
        });
    },
    async resend(id) {
        if (!(await Dialog.confirm('Gửi lại ngay file HL7 này lên FTP PACS (cùng nội dung, cùng MSH-10)?', { ok: 'Gửi lại' }))) return;
        const data = await api(`/api/his/push-log/${id}/resend`, { method: 'POST' });
        Notify.result(data);
        this.load();
    },
    async cancel(id) {
        if (!(await Dialog.confirm('Huỷ lần đẩy này? Gateway sẽ không tự gửi lại nữa.', { ok: 'Huỷ lần đẩy', danger: true }))) return;
        const data = await api(`/api/his/push-log/${id}/cancel`, { method: 'POST' });
        Notify.result(data);
        this.load();
    },
};
$('hl7-keyword').addEventListener('keydown', (e) => { if (e.key === 'Enter') Hl7Log.load(); });
['hl7-date-from', 'hl7-date-to'].forEach((id) => $(id).addEventListener('change', () => Hl7Log.load()));

// ---------------------------------------------------------------- WORKLIST RIS
const Worklist = {
    status: 'PENDING', items: [],
    setStatus(s) {
        this.status = s;
        document.querySelectorAll('.wl-status-btn').forEach((b) => b.classList.toggle('active', b.id === `wl-status-${s.toLowerCase()}`));
        this.load();
    },
    async load() {
        const p = new URLSearchParams({ status: this.status });
        if ($('wl-search-date').value) p.set('date', $('wl-search-date').value);
        if ($('wl-search-pid').value.trim()) p.set('patient_id', $('wl-search-pid').value.trim());
        if ($('wl-search-pname').value.trim()) p.set('patient_name', $('wl-search-pname').value.trim());
        if ($('wl-search-modality').value) p.set('modality', $('wl-search-modality').value);
        const tbody = $('worklist-table-body');
        tbody.innerHTML = UI.loadingRow(9, 'Đang truy vấn RIS Worklist & đối soát trạng thái…');
        const data = await api('/api/worklist?' + p.toString());
        const c = data.counts || { pending: 0, completed: 0, total: 0 };
        $('wl-pending-count').textContent = c.pending; $('wl-completed-count').textContent = c.completed; $('wl-all-count').textContent = c.total;
        this.items = data.items || [];
        $('wl-count-text').textContent = `${this.items.length} ca`;
        if (!data.success && data.message) {
            tbody.innerHTML = UI.emptyRow(9, 'Không tải được worklist', esc(data.message), 'alert');
            return;
        }
        if (!this.items.length) {
            tbody.innerHTML = UI.emptyRow(9, this.status === 'PENDING' ? 'Không còn ca chờ thực hiện' : 'Không có ca khớp điều kiện', 'Đổi ngày hoặc modality rồi bấm "Tải worklist".');
            return;
        }
        tbody.innerHTML = this.items.map((it, i) => {
            const d = it.scheduled_date && it.scheduled_date.length === 8 ? `${it.scheduled_date.slice(6, 8)}/${it.scheduled_date.slice(4, 6)}/${it.scheduled_date.slice(0, 4)}` : esc(it.scheduled_date || '');
            const tm = (it.scheduled_time || '').replace(/\D/g, '');
            const time = tm.length >= 4 ? `${tm.slice(0, 2)}:${tm.slice(2, 4)}` : '';
            return `<tr class="o-clickable ${it.is_completed ? 'o-muted-row' : ''}" onclick="Worklist.select(${i})">
                <td class="o-nowrap o-num">${d} ${time}</td><td class="o-num o-strong">${esc(it.patient_id)}</td><td>${esc(cleanName(it.patient_name))}</td>
                <td class="o-nowrap">${esc(it.patient_birth_date || '')} · ${esc(it.patient_sex || '')}</td><td class="o-num">${esc(it.accession_number)}</td>
                <td><div class="o-ellipsis" title="${esc(it.study_description)}">${esc(it.study_description || 'Khám bệnh')}</div></td>
                <td><span class="o-tag">${esc(it.modality || 'OT')}</span></td>
                <td>${it.is_completed ? `<span class="o-badge success" title="${esc(fmtRelative(it.completed_at))}">Đã đẩy PACS</span>` : '<span class="o-badge">Chờ thực hiện</span>'}</td>
                <td class="o-col-actions"><button class="o-btn ${it.is_completed ? '' : 'o-btn-primary'} o-btn-sm" onclick="event.stopPropagation();Worklist.select(${i})">${it.is_completed ? 'Đẩy bổ sung' : 'Thực hiện CLS'}</button></td></tr>`;
        }).join('');
    },
    select(i) {
        const it = this.items[i];
        if (!it) return;
        const d = it.scheduled_date && it.scheduled_date.length === 8 ? `${it.scheduled_date.slice(0, 4)}-${it.scheduled_date.slice(4, 6)}-${it.scheduled_date.slice(6, 8)}` : todayISO();
        Upload.prefill({
            patient_id: it.patient_id, patient_name: cleanName(it.patient_name), accession_number: it.accession_number, study_date: d,
            study_description: it.study_description, modality: it.modality, study_instance_uid: it.study_instance_uid,
            completed: it.is_completed, completed_at: it.completed_at, source: 'Worklist RIS',
        }, 'worklist');
    },
};
function cleanName(s) { return String(s || '').replace(/\^/g, ' ').replace(/\s+/g, ' ').trim(); }
['wl-search-pid', 'wl-search-pname'].forEach((id) => $(id).addEventListener('keydown', (e) => { if (e.key === 'Enter') Worklist.load(); }));
['wl-search-date', 'wl-search-modality'].forEach((id) => $(id).addEventListener('change', () => Worklist.load()));

// ---------------------------------------------------------------- TẢI KẾT QUẢ
const Upload = {
    files: [], main: 0, backView: 'worklist', confirmedSupplement: false,
    init() {
        const dz = $('upload-dropzone');
        ['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add('dragover'); }));
        ['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove('dragover'); }));
        dz.addEventListener('drop', (e) => { if (e.dataTransfer && e.dataTransfer.files) this.addFiles(e.dataTransfer.files); });
        $('manual-service-preset').innerHTML = '<option value="">— Chọn dịch vụ mẫu —</option>' +
            SERVICE_PRESETS.map(([n, m]) => `<option value="${esc(n)}|${m}">${esc(n)} (${m})</option>`).join('');
        ['manual-patient-id', 'manual-accession'].forEach((id) => $(id).addEventListener('input', debounce(() => this.render(), 200)));
        if (!$('manual-study-date').value) $('manual-study-date').value = todayISO();
    },
    fillModalities() {
        const allowed = Auth.allowedModalities();
        const list = allowed ? MODALITIES.filter((m) => allowed.includes(m[0])).concat(allowed.filter((c) => !MODALITIES.some((m) => m[0] === c)).map((c) => [c, c])) : MODALITIES;
        $('manual-modality').innerHTML = (allowed ? '' : '<option value="">Tự động nhận dạng</option>') + list.map(([c, n]) => `<option value="${c}">${c} — ${esc(n)}</option>`).join('');
        if (allowed && Auth.user.default_modality) $('manual-modality').value = Auth.user.default_modality;
        const wl = $('wl-search-modality');
        wl.innerHTML = (!allowed || allowed.length > 1 ? `<option value="">Tất cả modality${allowed ? ` (${allowed.join(', ')})` : ''}</option>` : '') + list.map(([c, n]) => `<option value="${c}">${c} — ${esc(n)}</option>`).join('');
        if (allowed && allowed.length === 1) wl.value = allowed[0];
        $('new-folder-modality').innerHTML = MODALITIES.map(([c, n]) => `<option value="${c}">${c} — ${esc(n)}</option>`).join('');
    },
    applyPreset() {
        const v = $('manual-service-preset').value;
        if (!v) return;
        const [desc, mod] = v.split('|');
        $('manual-study-desc').value = desc;
        if ([...$('manual-modality').options].some((o) => o.value === mod)) $('manual-modality').value = mod;
    },
    prefill(d, backView) {
        this.backView = backView;
        $('upload-back-crumb').textContent = VIEWS[backView] ? VIEWS[backView].title : 'Quay lại';
        $('manual-patient-id').value = d.patient_id || '';
        $('manual-patient-name').value = d.patient_name || '';
        $('manual-accession').value = d.accession_number || '';
        $('manual-study-uid').value = d.study_instance_uid || '';
        $('manual-study-date').value = d.study_date || todayISO();
        $('manual-study-desc').value = d.study_description || '';
        if (d.modality && [...$('manual-modality').options].some((o) => o.value === d.modality)) $('manual-modality').value = d.modality;
        $('banner-patient-name').textContent = `${d.patient_name || 'Bệnh nhân'}`;
        $('banner-patient-details').textContent = `Từ ${d.source} · Mã BN ${d.patient_id || '—'} · Số chỉ định ${d.accession_number || '—'} · ${d.study_description || ''}`;
        $('upload-ribbon').classList.toggle('o-hidden', !d.completed);
        this.confirmedSupplement = false;
        this.supplement = !!d.completed;
        $('upload-results-card').classList.add('o-hidden');
        UI.go('upload');
        if (d.completed) Notify.warn(`Chỉ định ${d.accession_number} đã có ảnh trên PACS${d.completed_at ? ` (${fmtRelative(d.completed_at)})` : ''} — file tải lên sẽ là ẢNH BỔ SUNG.`, 'Đẩy bổ sung');
    },
    reset() {
        ['manual-patient-id', 'manual-patient-name', 'manual-accession', 'manual-study-uid', 'manual-study-desc'].forEach((id) => { $(id).value = ''; });
        $('manual-study-date').value = todayISO();
        $('manual-service-preset').value = '';
        $('banner-patient-name').textContent = 'Ca khám mới';
        $('banner-patient-details').textContent = 'Nhập thông tin ca khám, hoặc chọn từ Worklist / Chuyển PACS';
        $('upload-ribbon').classList.add('o-hidden');
        this.supplement = false;
        this.files = []; this.main = 0;
        $('upload-results-card').classList.add('o-hidden');
        this.render();
    },
    pickFiles() { const f = $('file-input'); f.value = ''; f.click(); },
    addFiles(list) {
        [...list].forEach((f) => {
            const ext = f.name.slice(f.name.lastIndexOf('.')).toLowerCase();
            if (['.png', '.jpg', '.jpeg', '.pdf'].includes(ext)) this.files.push(f);
            else Notify.err(`File ${f.name} không được hỗ trợ (chỉ .png, .jpg, .pdf)`);
        });
        this.render();
    },
    removeFile(i) { this.files.splice(i, 1); if (this.main >= this.files.length) this.main = Math.max(0, this.files.length - 1); this.render(); },
    clearFiles() { this.files = []; this.main = 0; this.render(); },
    setMain(i) { this.main = i; this.render(); },
    render() {
        const box = $('file-list-container');
        $('file-count-badge').textContent = this.files.length;
        const hasPatient = $('manual-patient-id').value.trim() || $('manual-accession').value.trim();
        $('wf-step-1').className = hasPatient ? 'done' : 'current';
        $('wf-step-2').className = this.files.length ? 'done' : hasPatient ? 'current' : '';
        $('wf-step-3').className = this.files.length && hasPatient ? 'current' : '';
        if (!this.files.length) {
            box.innerHTML = `<div class="o-empty" style="padding:28px 8px">${icon('file', 'xl')}<h3>Chưa có file kết quả</h3><p>Kéo thả hoặc chọn file ảnh/PDF kết quả cận lâm sàng.</p></div>`;
            return;
        }
        if (this.main >= this.files.length) this.main = 0;
        const pid = ($('manual-patient-id').value.trim() || 'BN').replace(/[^A-Za-z0-9]/g, '');
        const acc = ($('manual-accession').value.trim() || 'SOCD').replace(/[^A-Za-z0-9]/g, '');
        box.innerHTML = this.files.map((f, i) => `
            <div class="o-file-row ${i === this.main ? 'main' : ''}">
                ${icon(f.name.toLowerCase().endsWith('.pdf') ? 'file' : 'image')}
                <label class="o-check o-small" title="File báo cáo chính"><input type="radio" name="main_report_file" ${i === this.main ? 'checked' : ''} onchange="Upload.setMain(${i})">${i === this.main ? '<b>Chính</b>' : 'Phụ'}</label>
                <span class="name" title="${esc(f.name)}">${esc(f.name)}</span>
                <span class="o-small o-muted o-nowrap">${(f.size / 1024).toFixed(1)} KB</span>
                <code class="o-nowrap" title="Tên DICOM dự kiến">${esc(`${pid}_${acc}_${String(i + 1).padStart(3, '0')}.dcm`)}</code>
                <button class="o-btn o-btn-sm o-btn-icon o-btn-danger" onclick="Upload.removeFile(${i})" title="Gỡ file">${icon('trash', 'xs')}</button>
            </div>`).join('');
    },
    async send() {
        if (!this.files.length) { Notify.err('Chọn ít nhất 1 file ảnh hoặc PDF'); return; }
        const pid = $('manual-patient-id').value.trim(), acc = $('manual-accession').value.trim();
        if (!pid && !acc && !(await Dialog.confirm('Chưa nhập Mã bệnh nhân và Số chỉ định.\nPACS có thể xếp ca vào mục "Unmatched" và không tìm thấy theo bệnh nhân.\n\nVẫn đẩy?', { title: 'Thiếu thông tin', ok: 'Vẫn đẩy', danger: true }))) return;
        if (this.supplement && !this.confirmedSupplement) {
            if (!(await Dialog.confirm(`Chỉ định ${acc} đã có ảnh trên PACS. Đẩy ${this.files.length} file BỔ SUNG?`, { title: 'Đẩy bổ sung', ok: 'Đẩy bổ sung' }))) return;
            this.confirmedSupplement = true;
        }
        const btn = $('btn-push-pacs');
        btn.disabled = true;
        btn.innerHTML = '<span class="o-spinner"></span> Đang đóng gói & gửi PACS…';
        const fd = new FormData();
        this.files.forEach((f) => fd.append('files', f));
        fd.append('main_report_filename', (this.files[this.main] || this.files[0]).name);
        fd.append('patient_id', pid);
        fd.append('patient_name', $('manual-patient-name').value);
        fd.append('study_date', $('manual-study-date').value);
        fd.append('accession_number', acc);
        fd.append('study_description', $('manual-study-desc').value);
        fd.append('modality', $('manual-modality').value);
        fd.append('study_instance_uid', $('manual-study-uid').value);
        const data = await api('/api/upload-manual', { method: 'POST', body: fd });
        btn.disabled = false;
        btn.innerHTML = `${icon('send')}Đẩy lên PACS`;
        Notify.result(data);
        $('upload-results-card').classList.remove('o-hidden');
        $('upload-results-list').innerHTML = (data.results || []).length ? `<div class="o-list-card"><table class="o-list"><thead><tr><th>File</th><th>Kết quả</th><th>Chi tiết</th></tr></thead><tbody>
            ${data.results.map((r) => `<tr><td>${esc(r.file)}</td><td>${r.success ? '<span class="o-badge success">Thành công</span>' : '<span class="o-badge danger">Thất bại</span>'}</td><td>${esc(r.message)}</td></tr>`).join('')}</tbody></table></div>`
            : `<div class="o-alert ${data.success ? 'success' : 'danger'}">${esc(data.message || '')}</div>`;
        if (data.success) {
            this.files = [];
            this.render();
            $('wf-step-3').className = 'done';
            His.loaded = false;
        }
    },
};

// ---------------------------------------------------------------- LỊCH SỬ
const History = {
    badge(s) {
        const map = { SUCCESS: ['success', 'Đã đẩy PACS'], RETRYING: ['warning', 'Đang thử lại'], FAILED: ['danger', 'Thất bại'], DUPLICATE: ['info', 'File trùng'] };
        const [cls, label] = map[s] || ['', s || 'Mới'];
        return `<span class="o-badge ${cls}">${esc(label)}</span>`;
    },
    async load() {
        const p = new URLSearchParams({ status: $('history-status-filter').value });
        if ($('history-search-kw').value.trim()) p.set('search', $('history-search-kw').value.trim());
        const tbody = $('history-table-body');
        tbody.innerHTML = UI.loadingRow(8);
        const data = await api('/api/studies?' + p.toString());
        const rows = data.studies || [];
        $('history-pager').textContent = `${rows.length} ca`;
        if (!data.success) { tbody.innerHTML = UI.emptyRow(8, 'Không tải được lịch sử', esc(data.message)); return; }
        tbody.innerHTML = rows.length ? rows.map((s) => `<tr>
            <td class="o-nowrap o-num">${fmtDT(s.created_at, true)}</td><td class="o-num o-strong">${esc(s.patient_id)}</td><td>${esc(s.patient_name)}</td>
            <td><div class="o-ellipsis" title="${esc(s.study_description)}">${esc(s.study_description)}</div></td><td class="o-num">${esc(s.accession_number)}</td>
            <td><span class="o-tag">${esc(s.modality || 'OT')}</span></td><td>${this.badge(s.status)}</td>
            <td><div class="o-ellipsis ${s.sop_instance_uid ? '' : 'o-text-danger'}" style="max-width:300px" title="${esc(s.sop_instance_uid || s.last_error)}">${s.sop_instance_uid ? `<code>${esc(s.sop_instance_uid)}</code>` : esc(s.last_error || '—')}</div></td></tr>`).join('')
            : UI.emptyRow(8, 'Chưa có ca nào');
    },
};

// ---------------------------------------------------------------- THIẾT LẬP
const SECRET_MASK = '********';
const Settings = {
    cfg: null, modalityRows: [], loaded: false,
    async enter() {
        if (!this.loaded) await this.load();
        const nav = $('settings-nav');
        nav.querySelectorAll('button').forEach((b) => { b.onclick = () => { $(b.dataset.target).scrollIntoView({ behavior: 'smooth', block: 'start' }); }; });
        const body = $('settings-body');
        body.style.maxHeight = `calc(100vh - ${body.getBoundingClientRect().top + window.scrollY}px)`;
        body.onscroll = () => {
            let active = nav.querySelector('button');
            nav.querySelectorAll('button').forEach((b) => { if ($(b.dataset.target).offsetTop - body.offsetTop <= body.scrollTop + 40) active = b; });
            nav.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b === active));
        };
    },
    async load() {
        const data = await api('/api/config');
        if (data.success === false || !data.pacs) { Notify.err(data.message || 'Không tải được cấu hình'); return; }
        this.cfg = data;
        delete this.cfg._status;
        const c = this.cfg;
        const set = (id, v) => { $(id).value = v ?? ''; };
        set('pacs-ip', c.pacs.ip); set('pacs-port', c.pacs.port); set('pacs-called', c.pacs.called_ae_title); set('pacs-calling', c.pacs.calling_ae_title);
        const sc = c.pacs.storage_commitment || {};
        set('web-port', (c.web_ui && c.web_ui.port) || 5000); $('sc-enabled').checked = !!sc.enabled; set('sc-port', sc.listen_port || 105);
        $('ris-enabled').checked = !!c.ris.enabled; set('ris-ip', c.ris.ip); set('ris-port', c.ris.port); set('ris-called', c.ris.called_ae_title); set('ris-calling', c.ris.calling_ae_title);
        const his = c.his || {};
        $('his-enabled').checked = !!his.enabled; set('his-server', his.server); set('his-port', his.port || 1433); set('his-database', his.database);
        set('his-user', his.user); this.setSecret('his-password', his.password); set('his-max-range', his.max_range_days || 31);
        const qr = c.pacs_qr || {};
        $('qr-enabled').checked = qr.enabled !== false; set('qr-ip', qr.ip); set('qr-port', qr.port || ''); set('qr-called', qr.called_ae_title);
        set('qr-timeout', qr.timeout_sec || 20); set('qr-max', qr.max_studies || 50);
        const h = c.pacs_hl7 || {};
        $('hl7-enabled').checked = !!h.enabled; set('hl7-ftp-host', h.ftp_host); set('hl7-ftp-port', h.ftp_port || 21); set('hl7-ftp-user', h.ftp_user);
        this.setSecret('hl7-ftp-password', h.ftp_password); set('hl7-ftp-folder', h.ftp_folder || '/hl7'); set('hl7-msg-start', h.message_id_start || 900000001);
        $('hl7-ftp-passive').checked = h.ftp_passive !== false; $('hl7-ack-enabled').checked = h.ack_enabled !== false;
        this.renderFolders();
        this.loadModalityMap();
        this.loaded = true;
    },
    setSecret(id, stored) { const el = $(id); el.value = ''; el.placeholder = stored ? '•••••••• đã lưu — để trống nếu không đổi' : 'Chưa nhập mật khẩu'; },
    secret(id) { return $(id).value || SECRET_MASK; },
    hisForm() {
        return { enabled: $('his-enabled').checked, server: $('his-server').value.trim(), port: parseInt($('his-port').value, 10) || 1433,
            database: $('his-database').value.trim(), user: $('his-user').value.trim(), password: this.secret('his-password'),
            max_range_days: parseInt($('his-max-range').value, 10) || 31 };
    },
    hl7Form() {
        return { enabled: $('hl7-enabled').checked, ftp_host: $('hl7-ftp-host').value.trim(), ftp_port: parseInt($('hl7-ftp-port').value, 10) || 21,
            ftp_user: $('hl7-ftp-user').value.trim(), ftp_password: this.secret('hl7-ftp-password'), ftp_folder: $('hl7-ftp-folder').value.trim() || '/hl7',
            ftp_passive: $('hl7-ftp-passive').checked, ack_enabled: $('hl7-ack-enabled').checked,
            message_id_start: parseInt($('hl7-msg-start').value, 10) || 900000001 };
    },
    renderFolders() {
        const folders = (this.cfg.watcher && this.cfg.watcher.watch_folders) || [];
        $('folders-list').innerHTML = folders.length ? folders.map((f, i) => {
            const path = typeof f === 'string' ? f : f.path;
            const mod = typeof f === 'string' ? (this.cfg.metadata.modality || 'OT') : (f.modality || 'OT');
            return `<tr><td><code>${esc(path)}</code></td><td><span class="o-tag">${esc(mod)}</span> <span class="o-small o-muted">${esc(modName(mod))}</span></td>
                <td class="o-col-actions"><button class="o-btn o-btn-sm o-btn-icon o-btn-danger" title="Xoá dòng" onclick="Settings.removeFolder(${i})">${icon('trash', 'xs')}</button></td></tr>`;
        }).join('') : '<tr><td colspan="3" class="o-muted">Chưa có thư mục theo dõi</td></tr>';
    },
    addFolder() {
        const path = $('new-folder-path').value.trim();
        if (!path) { Notify.err('Nhập đường dẫn thư mục'); return; }
        this.cfg.watcher.watch_folders = this.cfg.watcher.watch_folders || [];
        this.cfg.watcher.watch_folders.push({ path, modality: $('new-folder-modality').value });
        $('new-folder-path').value = '';
        this.renderFolders();
        this.dirty();
    },
    removeFolder(i) { this.cfg.watcher.watch_folders.splice(i, 1); this.renderFolders(); this.dirty(); },
    dirty() { $('settings-dirty-note').textContent = 'Có thay đổi chưa lưu'; },
    async loadModalityMap() {
        const tbody = $('modality-map-list');
        tbody.innerHTML = UI.loadingRow(5);
        const data = await api('/api/his/modality-map');
        const note = $('modality-map-note');
        if (!data.success) { tbody.innerHTML = UI.emptyRow(5, 'Không tải được bảng modality', esc(data.message)); return; }
        this.modalityRows = data.rows || [];
        $('modality-options').innerHTML = (data.common_modalities || []).map((m) => `<option value="${esc(m)}"></option>`).join('');
        note.classList.toggle('o-hidden', !data.his_error);
        note.textContent = data.his_error ? `Không lấy được tên nhóm từ HIS: ${data.his_error}` : '';
        const dash = '<span class="o-muted">— trống —</span>';
        tbody.innerHTML = this.modalityRows.length ? this.modalityRows.map((r, i) => `<tr>
            <td><code>${esc(r.code)}</code></td><td>${esc(r.name) || dash}</td><td>${r.his_default ? `<span class="o-tag gray">${esc(r.his_default)}</span>` : dash}</td>
            <td>${r.suggested ? `<span class="o-tag teal">${esc(r.suggested)}</span>` : ''}</td>
            <td><input type="text" class="o-input o-input-sm modality-map-input" data-index="${i}" list="modality-options" maxlength="16" value="${esc(r.effective)}" placeholder="(trống)" style="text-transform:uppercase"></td></tr>`).join('')
            : '<tr><td colspan="5" class="o-muted">Chưa có nhóm dịch vụ</td></tr>';
        tbody.querySelectorAll('input').forEach((el) => el.addEventListener('input', () => this.dirty()));
    },
    collectModalityMap() {
        const map = {};
        document.querySelectorAll('.modality-map-input').forEach((el) => { const r = this.modalityRows[+el.dataset.index]; if (r) map[r.code] = el.value.trim().toUpperCase(); });
        return Object.keys(map).length ? map : ((this.cfg.his || {}).modality_map || {});
    },
    applySuggested() {
        let n = 0;
        document.querySelectorAll('.modality-map-input').forEach((el) => { const r = this.modalityRows[+el.dataset.index]; if (r && r.suggested && !el.value.trim()) { el.value = r.suggested; n++; } });
        if (n) this.dirty();
        Notify.show(n ? `Đã điền gợi ý cho ${n} nhóm — bấm "Lưu" để áp dụng` : 'Không có nhóm trống nào có gợi ý');
    },
    resetModalities() {
        document.querySelectorAll('.modality-map-input').forEach((el) => { const r = this.modalityRows[+el.dataset.index]; if (r) el.value = r.his_default; });
        this.dirty();
        Notify.show('Đã đưa về giá trị HIS — bấm "Lưu" để áp dụng');
    },
    async save() {
        if (!this.cfg) return;
        const c = this.cfg;
        c.pacs.ip = $('pacs-ip').value.trim(); c.pacs.port = parseInt($('pacs-port').value, 10);
        c.pacs.called_ae_title = $('pacs-called').value.trim(); c.pacs.calling_ae_title = $('pacs-calling').value.trim();
        c.ris.enabled = $('ris-enabled').checked; c.ris.ip = $('ris-ip').value.trim(); c.ris.port = parseInt($('ris-port').value, 10);
        c.ris.called_ae_title = $('ris-called').value.trim(); c.ris.calling_ae_title = $('ris-calling').value.trim();
        c.his = Object.assign({}, c.his, this.hisForm());
        c.his.modality_map = this.collectModalityMap();
        c.pacs_hl7 = Object.assign({}, c.pacs_hl7, this.hl7Form());
        c.pacs_qr = Object.assign({}, c.pacs_qr, {
            enabled: $('qr-enabled').checked, ip: $('qr-ip').value.trim(), port: parseInt($('qr-port').value, 10) || 0,
            called_ae_title: $('qr-called').value.trim(), timeout_sec: parseInt($('qr-timeout').value, 10) || 20,
            max_studies: parseInt($('qr-max').value, 10) || 50 });
        const webPort = parseInt($('web-port').value, 10), scPort = parseInt($('sc-port').value, 10);
        if (!(webPort >= 1 && webPort <= 65535) || !(scPort >= 1 && scPort <= 65535) || webPort === scPort) {
            Notify.err('Cổng không hợp lệ (1-65535) hoặc cổng Web trùng cổng Storage Commitment');
            return;
        }
        const oldWeb = (c.web_ui && c.web_ui.port) || 5000;
        if (webPort !== oldWeb && !(await Dialog.confirm(`Đổi cổng Web từ ${oldWeb} sang ${webPort}?\nDịch vụ sẽ khởi động lại; Client Agent cần sửa server_url.`, { ok: 'Đổi cổng' }))) return;
        c.web_ui = Object.assign({}, c.web_ui, { port: webPort });
        c.pacs.storage_commitment = Object.assign({}, c.pacs.storage_commitment, { enabled: $('sc-enabled').checked, listen_port: scPort });
        const data = await api('/api/config', { json: c });
        Notify.result(data, 'Đã lưu cấu hình');
        if (!data.success) return;
        $('settings-dirty-note').textContent = '';
        His.catalogs = null; His.loaded = false; UI.hisEnabled = null;
        if (data.restarting) reloadWhenServiceIsBack(webPort);
        else { this.loaded = false; this.load(); }
    },
    async test(url, body, label) {
        Notify.show(`Đang kiểm tra ${label}…`);
        const data = await api(url, { json: body });
        Notify.result(data);
    },
    testPacs() { this.test('/api/test-pacs', { ip: $('pacs-ip').value.trim(), port: parseInt($('pacs-port').value, 10), called_ae_title: $('pacs-called').value.trim(), calling_ae_title: $('pacs-calling').value.trim() }, 'PACS'); },
    testRis() { this.test('/api/test-ris', { enabled: $('ris-enabled').checked, ip: $('ris-ip').value.trim(), port: parseInt($('ris-port').value, 10), called_ae_title: $('ris-called').value.trim(), calling_ae_title: $('ris-calling').value.trim() }, 'RIS'); },
    testHis() { this.test('/api/his/test', this.hisForm(), 'HIS'); },
    testFtp() { this.test('/api/pacs-hl7/test', this.hl7Form(), 'FTP PACS'); },
};
document.querySelectorAll('#view-settings input, #view-settings select').forEach((el) => el.addEventListener('change', () => { if (el.id !== 'new-folder-path' && el.id !== 'new-folder-modality') Settings.dirty(); }));

/** Dịch vụ đang khởi động lại: chờ máy chủ lên lại rồi tải lại trang (hoặc chuyển cổng mới). */
function reloadWhenServiceIsBack(newPort) {
    if (newPort && String(newPort) !== (window.location.port || '80')) {
        const url = `${location.protocol}//${location.hostname}:${newPort}/`;
        Notify.show(`Đã đổi cổng Web sang ${newPort}. Đang chuyển tới ${url} …`);
        setTimeout(() => { window.location.href = url; }, 12000);
        return;
    }
    let attempts = 0;
    const poll = () => {
        attempts++;
        fetch('/login', { cache: 'no-store' }).then((r) => { if (r.ok) window.location.reload(); else throw new Error(); })
            .catch(() => { if (attempts < 30) setTimeout(poll, 2000); else Notify.err('Dịch vụ chưa phản hồi, kiểm tra Windows Service TTSG_DicomGateway.'); });
    };
    setTimeout(poll, 6000);
}

// ---------------------------------------------------------------- NƠI THỰC HIỆN
function modalityChecks(cls, selected) {
    return `<div class="o-checks-grid">${MODALITIES.map(([c, n]) => `<label title="${esc(n)}"><input type="checkbox" class="${cls}" value="${c}" ${selected.includes(c) || selected.includes('*') ? 'checked' : ''}>${c}</label>`).join('')}</div>`;
}
const Stations = {
    items: [],
    async load() {
        const tbody = $('stations-table-body');
        tbody.innerHTML = UI.loadingRow(7);
        const data = await api('/api/admin/stations');
        if (!data.success) { tbody.innerHTML = UI.emptyRow(7, 'Không tải được danh sách', esc(data.message)); return; }
        this.items = data.stations || [];
        $('stations-pager').textContent = `${this.items.length} nơi thực hiện`;
        tbody.innerHTML = this.items.length ? this.items.map((s) => `<tr class="o-clickable" onclick="Stations.openEdit('${esc(s.id)}')">
            <td class="o-strong">${esc(s.id)}</td><td>${esc(s.name)}</td><td class="o-muted">${esc(s.department)}</td>
            <td>${(s.allowed_modalities || []).map((m) => `<span class="o-tag">${esc(m)}</span>`).join('') || '<span class="o-muted">chưa gán</span>'}</td>
            <td><span class="o-tag teal">${esc(s.default_modality || (s.allowed_modalities || [])[0] || '—')}</span></td>
            <td>${s.api_key ? '<span class="o-badge success">Đã cấp mã</span>' : '<span class="o-badge">Chưa cấp</span>'}</td>
            <td class="o-col-actions" onclick="event.stopPropagation()">
                <button class="o-btn o-btn-link o-btn-sm" onclick="Stations.showKey('${esc(s.id)}')">${icon('key', 'xs')}${s.api_key ? 'Mã Agent' : 'Tạo mã'}</button>
                ${s.api_key ? `<button class="o-btn o-btn-link o-btn-sm" onclick="Stations.regenKey('${esc(s.id)}')">Tạo lại</button>` : ''}
                ${this.items.length > 1 ? `<button class="o-btn o-btn-sm o-btn-icon o-btn-danger" title="Xoá" onclick="Stations.remove('${esc(s.id)}')">${icon('trash', 'xs')}</button>` : ''}
            </td></tr>`).join('') : UI.emptyRow(7, 'Chưa có nơi thực hiện');
    },
    openNew() { this.openForm(null); },
    openEdit(id) { this.openForm(this.items.find((s) => s.id === id)); },
    openForm(st) {
        Dialog.open({
            title: st ? `Nơi thực hiện: ${st.id}` : 'Nơi thực hiện mới',
            body: `<div class="o-form-row"><label for="edit-station-id">Mã (viết hoa)</label><input id="edit-station-id" class="o-input" style="text-transform:uppercase" placeholder="US_03" value="${esc(st ? st.id : '')}" ${st ? 'disabled' : ''}></div>
                <div class="o-form-row"><label for="edit-station-name">Tên phòng</label><input id="edit-station-name" class="o-input" placeholder="Phòng Siêu âm 03" value="${esc(st ? st.name : '')}"></div>
                <div class="o-form-row"><label for="edit-station-dept">Khoa / phòng ban</label><input id="edit-station-dept" class="o-input" value="${esc(st ? st.department : 'Khoa Chẩn đoán hình ảnh')}"></div>
                <div class="o-form-row"><label for="edit-station-icon">Biểu tượng</label><input id="edit-station-icon" class="o-input" value="${esc(st ? st.icon : 'US')}"></div>
                <div class="o-form-row" style="align-items:start"><label>Modality được phép</label>${modalityChecks('station-mod-cb', st ? (st.allowed_modalities || []) : ['US'])}</div>`,
            buttons: [{ label: 'Lưu', primary: true, onClick: () => this.save() }, { label: 'Huỷ bỏ' }],
        });
    },
    async save() {
        const mods = [...document.querySelectorAll('.station-mod-cb:checked')].map((c) => c.value);
        if (!mods.length) { Notify.err('Chọn ít nhất 1 modality'); return false; }
        const payload = { id: $('edit-station-id').value.trim().toUpperCase(), name: $('edit-station-name').value.trim(), department: $('edit-station-dept').value.trim(),
            icon: $('edit-station-icon').value.trim() || 'US', allowed_modalities: mods, default_modality: mods[0] };
        if (!payload.id || !payload.name) { Notify.err('Nhập mã và tên nơi thực hiện'); return false; }
        const data = await api('/api/admin/stations', { json: payload });
        Notify.result(data);
        if (data.success) this.load();
        return !!data.success;
    },
    async showKey(id) {
        const st = this.items.find((s) => s.id === id);
        if (st && st.api_key) { Dialog.copyBox(`Mã Client Agent — ${id}`, 'Dán vào client_config.yaml (station_key) trên máy trạm:', st.api_key); return; }
        this.requestKey(id);
    },
    async regenKey(id) {
        if (!(await Dialog.confirm(`Tạo mã mới cho ${id}? Client Agent dùng mã cũ sẽ bị từ chối cho tới khi cập nhật.`, { ok: 'Tạo mã mới', danger: true }))) return;
        this.requestKey(id);
    },
    async requestKey(id) {
        const data = await api(`/api/admin/stations/${encodeURIComponent(id)}/api-key`, { method: 'POST' });
        if (!data.success) { Notify.err(data.message || 'Lỗi tạo mã'); return; }
        this.load();
        Dialog.copyBox(`Mã Client Agent mới — ${id}`, 'Dán vào client_config.yaml (station_key):', data.api_key);
    },
    async remove(id) {
        if (!(await Dialog.confirm(`Xoá nơi thực hiện ${id}?`, { ok: 'Xoá', danger: true }))) return;
        const data = await api(`/api/admin/stations/${encodeURIComponent(id)}`, { method: 'DELETE' });
        Notify.result(data);
        this.load();
    },
};

// ---------------------------------------------------------------- NGƯỜI DÙNG
const Users = {
    items: [],
    async load() {
        const tbody = $('users-table-body');
        tbody.innerHTML = UI.loadingRow(6);
        const data = await api('/api/admin/users');
        if (!data.success) { tbody.innerHTML = UI.emptyRow(6, 'Không tải được danh sách', esc(data.message)); return; }
        this.items = data.users || [];
        $('users-pager').textContent = `${this.items.length} tài khoản`;
        const admins = this.items.filter((u) => u.role === 'ADMIN').length;
        tbody.innerHTML = this.items.map((u) => {
            const isAdm = u.role === 'ADMIN';
            const canDel = !(Auth.user && Auth.user.username === u.username) && !(isAdm && admins <= 1);
            return `<tr class="o-clickable" onclick="Users.openEdit('${esc(u.username)}')">
                <td class="o-strong">${esc(u.username)}</td><td>${esc(u.full_name)}</td><td class="o-muted">${esc(u.department)}</td>
                <td>${isAdm ? '<span class="o-badge brand">Quản trị viên</span>' : '<span class="o-badge">Kỹ thuật viên</span>'}</td>
                <td>${isAdm ? '<span class="o-muted">Tất cả</span>' : ((u.allowed_modalities || []).map((m) => `<span class="o-tag">${esc(m)}</span>`).join('') || '<span class="o-muted">chưa gán</span>')}</td>
                <td class="o-col-actions" onclick="event.stopPropagation()">${canDel ? `<button class="o-btn o-btn-sm o-btn-icon o-btn-danger" title="Xoá" onclick="Users.remove('${esc(u.username)}')">${icon('trash', 'xs')}</button>` : ''}</td></tr>`;
        }).join('') || UI.emptyRow(6, 'Chưa có tài khoản');
    },
    openNew() { this.openForm(null); },
    openEdit(name) { this.openForm(this.items.find((u) => u.username === name)); },
    openForm(u) {
        Dialog.open({
            title: u ? `Tài khoản: ${u.username}` : 'Tài khoản mới',
            body: `<div class="o-form-row"><label for="edit-user-name">Tên đăng nhập</label><input id="edit-user-name" class="o-input" value="${esc(u ? u.username : '')}" ${u ? 'disabled' : ''} placeholder="ktv_sieuam2"></div>
                <div class="o-form-row"><label for="edit-user-fullname">Họ tên</label><input id="edit-user-fullname" class="o-input" value="${esc(u ? u.full_name : '')}"></div>
                <div class="o-form-row"><label for="edit-user-department">Khoa / phòng ban</label><input id="edit-user-department" class="o-input" value="${esc(u ? u.department : '')}"></div>
                <div class="o-form-row"><label for="edit-user-pwd">Mật khẩu</label><input type="password" id="edit-user-pwd" class="o-input" autocomplete="new-password" placeholder="${u ? 'Để trống nếu không đổi' : 'Bắt buộc, tối thiểu 6 ký tự'}"></div>
                <div class="o-form-row"><label for="edit-user-role">Vai trò</label><select id="edit-user-role" class="o-input" onchange="$('edit-user-mods-row').style.display=this.value==='ADMIN'?'none':''">
                    <option value="TECHNICIAN">Kỹ thuật viên (giới hạn theo modality)</option><option value="ADMIN">Quản trị viên (toàn quyền)</option></select></div>
                <div class="o-form-row" id="edit-user-mods-row" style="align-items:start"><label>Modality được phép</label>${modalityChecks('user-mod-cb', u ? (u.allowed_modalities || []) : ['US'])}</div>`,
            buttons: [{ label: 'Lưu', primary: true, onClick: () => this.save(!u) }, { label: 'Huỷ bỏ' }],
        });
        $('edit-user-role').value = u ? u.role : 'TECHNICIAN';
        $('edit-user-mods-row').style.display = $('edit-user-role').value === 'ADMIN' ? 'none' : '';
    },
    async save(isNew) {
        const role = $('edit-user-role').value;
        const mods = role === 'ADMIN' ? ['*'] : [...document.querySelectorAll('.user-mod-cb:checked')].map((c) => c.value);
        if (!mods.length) { Notify.err('Chọn ít nhất 1 modality cho kỹ thuật viên'); return false; }
        const payload = { username: $('edit-user-name').value.trim(), full_name: $('edit-user-fullname').value.trim(), department: $('edit-user-department').value.trim(), role, allowed_modalities: mods };
        const pwd = $('edit-user-pwd').value;
        if (pwd) payload.password = pwd;
        if (!payload.username || !payload.full_name) { Notify.err('Nhập tên đăng nhập và họ tên'); return false; }
        if (isNew && pwd.length < 6) { Notify.err('Mật khẩu tối thiểu 6 ký tự'); return false; }
        const data = await api('/api/admin/users', { json: payload });
        Notify.result(data);
        if (data.success) this.load();
        return !!data.success;
    },
    async remove(name) {
        if (!(await Dialog.confirm(`Xoá tài khoản ${name}?`, { ok: 'Xoá', danger: true }))) return;
        const data = await api(`/api/admin/users/${encodeURIComponent(name)}`, { method: 'DELETE' });
        Notify.result(data);
        this.load();
    },
};

// ---------------------------------------------------------------- BẢN QUYỀN
const License = {
    init() {
        UI.bindTabs($('view-license'));
        const dz = $('lic-dropzone');
        ['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add('dragover'); }));
        ['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove('dragover'); }));
        dz.addEventListener('drop', (e) => { const f = e.dataTransfer && e.dataTransfer.files; if (f && f.length) { $('lic-file-input').files = f; this.fileSelected(f); } });
    },
    async load() {
        const data = await api('/api/license/status');
        if (!data.success) { Notify.err(data.message || 'Không đọc được bản quyền'); return; }
        const l = data.license || {};
        $('lic-hardware-id-input').value = l.hardware_id || '—';
        $('lic-customer-name').textContent = l.customer_name || 'Khách hàng dùng thử';
        $('lic-plan-name').textContent = l.plan_name || 'Bản dùng thử 30 ngày';
        $('lic-expiration-date').textContent = l.expiration_date === 'PERMANENT' ? 'Vĩnh viễn' : (l.expiration_date || '—');
        $('lic-max-stations').textContent = l.is_valid ? (l.max_stations ? `${l.max_stations} trạm` : 'Không giới hạn') : '0 (bản quyền không hợp lệ)';
        const days = $('lic-days-remaining'), prog = $('lic-trial-progress-container');
        prog.classList.add('o-hidden');
        if (!l.is_valid && l.status !== 'EXPIRED') { days.innerHTML = `<span class="o-text-danger">Không hợp lệ (${esc(l.status)})</span>`; }
        else if (l.expiration_date === 'PERMANENT') { days.innerHTML = '<span class="o-text-success">Vô thời hạn</span>'; }
        else if (l.days_remaining <= 0) { days.innerHTML = `<span class="o-text-danger">Đã hết hạn (${esc(l.expiration_date)})</span>`; }
        else {
            days.innerHTML = `<span class="${l.days_remaining < 7 ? 'o-text-warning' : 'o-text-success'}">${l.days_remaining} ngày</span>`;
            if (l.status === 'DEMO') {
                const remain = Math.min(30, Math.max(0, l.days_remaining));
                prog.classList.remove('o-hidden');
                $('lic-progress-text').textContent = `Còn ${remain} / 30 ngày`;
                $('lic-progress-fill').style.width = `${Math.round(remain / 30 * 100)}%`;
            }
        }
        const badge = $('lic-badge-status');
        const map = { VALID: ['success', 'Hợp lệ'], DEMO: ['warning', 'Dùng thử'], EXPIRED: ['danger', 'Hết hạn'] };
        const [cls, label] = map[l.status] || ['danger', l.status || 'Chưa hợp lệ'];
        badge.className = `o-ribbon ${cls}`;
        badge.textContent = label;
        const mods = l.allowed_modalities || ['*'];
        $('lic-modalities-badges').innerHTML = mods.includes('*') || mods.includes('ALL') ? '<span class="o-badge success">Toàn bộ modality</span>' : mods.map((m) => `<span class="o-tag">${esc(m)}</span>`).join('');
        const box = $('lic-message-box');
        box.className = `o-alert ${l.is_valid ? (l.status === 'DEMO' ? 'warning' : 'success') : 'danger'}`;
        box.innerHTML = `${icon('shield')}<div>${esc(l.message || 'Hệ thống hoạt động bình thường.')}</div>`;
    },
    copyHwid() {
        const v = $('lic-hardware-id-input').value;
        navigator.clipboard.writeText(v).then(() => Notify.ok(`Đã sao chép mã máy ${v}`)).catch(() => { $('lic-hardware-id-input').select(); document.execCommand('copy'); Notify.ok('Đã sao chép mã máy'); });
    },
    fileSelected(files) {
        const f = files && files[0];
        if (f) $('lic-file-name-label').textContent = `Đã chọn: ${f.name} (${(f.size / 1024).toFixed(1)} KB)`;
    },
    async activate() {
        let key = $('lic-text-input').value.trim();
        const f = $('lic-file-input').files && $('lic-file-input').files[0];
        if (f) { try { key = await f.text(); } catch (e) { Notify.err('Không đọc được file: ' + e.message); return; } }
        if (!key) { Notify.err('Chọn file license.key hoặc dán chuỗi bản quyền'); return; }
        const data = await api('/api/license/activate', { json: { license_key: key } });
        Notify.result(data);
        if (data.success) { $('lic-file-input').value = ''; $('lic-text-input').value = ''; $('lic-file-name-label').textContent = 'Kéo thả file license.key vào đây hoặc bấm để chọn'; this.load(); }
    },
    async applyPatch() {
        const f = $('system-patch-file-input').files && $('system-patch-file-input').files[0];
        if (!f) { Notify.err('Chọn file bản vá .pkg'); return; }
        if (!(await Dialog.confirm(`Nâng cấp hệ thống bằng bản vá ${f.name}?`, { ok: 'Cập nhật' }))) return;
        const btn = $('btn-apply-patch'), msg = $('patch-status-msg');
        btn.disabled = true;
        btn.innerHTML = '<span class="o-spinner"></span> Đang nâng cấp…';
        msg.className = 'o-alert'; msg.textContent = 'Đang tải lên và kiểm tra chữ ký RSA…';
        const fd = new FormData(); fd.append('file', f);
        const data = await api('/api/system/update-patch', { method: 'POST', body: fd });
        Notify.result(data);
        msg.className = `o-alert ${data.success ? 'success' : 'danger'}`;
        msg.textContent = data.message || '';
        if (data.success) { if (data.restarting) reloadWhenServiceIsBack(); else setTimeout(() => window.location.reload(), 2000); }
        else { btn.disabled = false; btn.innerHTML = `${icon('package')}Cập nhật ngay`; }
    },
};

// ---------------------------------------------------------------- NHẬT KÝ HỆ THỐNG
const Logs = {
    async load() {
        const data = await api('/api/logs');
        const term = $('log-terminal');
        const atBottom = term.scrollHeight - term.scrollTop - term.clientHeight < 40;
        term.innerHTML = (data.logs || []).map((l) => `<div class="${l.includes('[ERROR]') ? 'ERROR' : l.includes('[WARNING]') ? 'WARNING' : ''}">${esc(l)}</div>`).join('');
        if (atBottom || !this._loaded) term.scrollTop = term.scrollHeight;
        this._loaded = true;
    },
};

// ---------------------------------------------------------------- khởi động
async function init() {
    UI.syncThemeLabel();
    if (!(await Auth.load())) return;
    Upload.init();
    Upload.fillModalities();
    License.init();
    $('wl-search-date').value = todayISO();
    Upload.render();
    Status.poll();
    setInterval(() => Status.poll(), 10000);
    setInterval(() => {
        if (document.hidden) return;
        if (UI.current === 'logs' && $('logs-auto').checked) Logs.load();
        if (UI.current === 'hl7log') Hl7Log.load();
    }, 15000);
    let view = location.hash.slice(1);
    if (!VIEWS[view] || !UI.allowed(view)) {
        const cat = await His.loadCatalogs();
        UI.hisEnabled = cat.code !== 'HIS_DISABLED';
        view = UI.defaultView();
    }
    UI.go(view);
}
init();
