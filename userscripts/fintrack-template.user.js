// ==UserScript==
// @name         fintrack — <Bank> statement sender (template)
// @namespace    fintrack
// @version      0.1.0
// @description  Copy this file per bank. After you log in, it sends the
//               latest statement file (and optionally the balance) to your
//               own fintrack server. See userscripts/README.md.
// @match        https://bank.example.com/*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @connect      localhost
// @connect      127.0.0.1
// ==/UserScript==

(function () {
    'use strict';

    // -- Settings: kept in Tampermonkey's storage, never in this file --------
    // Set them from the Tampermonkey menu ("fintrack: settings") once per
    // script. FINTRACK_API_TOKEN on the server must match the token here.
    const DEFAULTS = { url: 'http://localhost:5003', snapshot: '', token: '' };

    function settings() {
        return {
            url: GM_getValue('url', DEFAULTS.url).replace(/\/+$/, ''),
            snapshot: GM_getValue('snapshot', DEFAULTS.snapshot),
            token: GM_getValue('token', DEFAULTS.token),
        };
    }

    GM_registerMenuCommand('fintrack: settings', () => {
        const s = settings();
        const url = prompt('fintrack server URL', s.url);
        if (url === null) return;
        const snapshot = prompt('Snapshot name', s.snapshot);
        if (snapshot === null) return;
        const token = prompt('API token (FINTRACK_API_TOKEN)', s.token);
        if (token === null) return;
        GM_setValue('url', url.trim());
        GM_setValue('snapshot', snapshot.trim());
        GM_setValue('token', token.trim());
    });

    // -- Talking to fintrack ---------------------------------------------------

    function apiUrl(path) {
        const s = settings();
        if (!s.snapshot || !s.token) {
            throw new Error('fintrack: set the snapshot and token first (Tampermonkey menu).');
        }
        return `${s.url}/s/${encodeURIComponent(s.snapshot)}/api/${path}`;
    }

    function request(method, path, data, headers = {}) {
        return new Promise((resolve, reject) => {
            GM_xmlhttpRequest({
                method,
                url: apiUrl(path),
                data,
                headers: { Authorization: `Bearer ${settings().token}`, ...headers },
                onload: r => {
                    let body;
                    try { body = JSON.parse(r.responseText); } catch (e) { body = { ok: false, error: r.responseText }; }
                    (r.status < 300 ? resolve : reject)(body);
                },
                onerror: () => reject({ ok: false, error: 'could not reach fintrack' }),
            });
        });
    }

    // Stage a statement file. `content` is a Blob or a string (QFX/OFX/CSV).
    // fintrack picks the account from the file itself; pass `account` (its
    // name or id) only for a file it can't place. Resending a file or an
    // overlapping date range is safe: duplicates are skipped or flagged.
    function sendStatement(filename, content, account) {
        const form = new FormData();
        const blob = content instanceof Blob ? content : new Blob([content]);
        form.append('file', blob, filename);
        if (account) form.append('account', account);
        return request('POST', 'import', form);
    }

    // Record a balance read off the page. For cards and loans send the amount
    // owed as a positive number; fintrack stores it as owed (negative).
    function sendBalance(account, balance, { available, asOf, institution } = {}) {
        const body = { account, balance: String(balance) };
        if (available != null) body.available = String(available);
        if (asOf) body.as_of = asOf;  // YYYY-MM-DD, default today
        if (institution) body.institution = institution;
        return request('POST', 'balance', JSON.stringify(body),
            { 'Content-Type': 'application/json' });
    }

    // A small status line in the page corner, so a failure is never silent.
    function notify(text, ok = true) {
        const el = document.createElement('div');
        el.textContent = text;
        el.style.cssText = 'position:fixed;bottom:12px;right:12px;z-index:2147483647;' +
            'padding:8px 12px;border-radius:6px;font:13px system-ui;color:#fff;' +
            `background:${ok ? '#15803d' : '#b91c1c'}`;
        document.body.appendChild(el);
        setTimeout(() => el.remove(), ok ? 6000 : 20000);
    }

    function summarize(result) {
        return (result.files || []).map(f => f.status === 'staged'
            ? `${f.filename} → ${f.account}: ${f.new} new, ${f.flagged} flagged`
            : `${f.filename}: ${f.message || f.status}`).join('\n') || result.error;
    }

    // -- The bank-specific part ----------------------------------------------
    // Replace this with the steps for one bank, e.g. fetch the activity
    // download the site's own "Download" button uses (last ~60 days, QFX),
    // then send it. Use the endpoints the page itself calls, with the
    // logged-in session's cookies (a same-origin fetch()), so no password is
    // ever stored. Keep it to reading: never submit forms or move money.
    async function run() {
        // const res = await fetch('/path/the/download/button/uses?format=qfx', { credentials: 'include' });
        // if (!res.ok) throw new Error(`download failed: ${res.status}`);
        // const result = await sendStatement('Bank_Activity.qfx', await res.blob());
        // notify(summarize(result));
        //
        // const text = document.querySelector('[data-testid="current-balance"]')?.textContent;
        // await sendBalance('Everyday Checking', text.replace(/[^0-9.-]/g, ''));
        throw new Error('fintrack template: fill in run() for this bank.');
    }

    GM_registerMenuCommand('fintrack: send statement now', () => {
        run().catch(err => notify(`fintrack: ${err.message || summarize(err) || err}`, false));
    });
})();
