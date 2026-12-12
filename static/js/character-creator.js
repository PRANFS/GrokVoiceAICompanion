/**
 * Grok Voice AI Companion - Character Creator (plan B6, UI side of B8)
 *
 * Owns the "Create Character" modal (#character-modal): the three steps
 * (Describe, Choose, Wait), the "My characters" list (rename, delete, retry,
 * "Fix neck seam", PSD download, "Import tuning...", "Remove tuning"), every
 * /characters API call those need, and the status polling of characters that
 * are being made.
 *
 * Tuning import (B8): the file is checked before it is stored, with
 * CharacterRigCore.checkSettings against the PSD fingerprint of that character
 * (the on-screen player's core.modelId, or RigRuntime.fingerprint of its
 * layers.psd); a file for another PSD or not a settings export is refused.
 *
 * Portraits: while they are being generated, leaving the page asks first
 * (beforeunload); a finished set that was not turned into a character yet is
 * kept in sessionStorage and offered again after a reload.
 *
 * Polling: every 3 s while the modal is open, every 10 s after it closes,
 * stopping at "ready" or "failed"; at most one timer per character; polling
 * only reads (GET) and never creates work. When a watched character becomes
 * ready it calls window.onCharacterReady(id) (defined by app.js).
 *
 * All user-visible text goes into the page with textContent. This file never
 * uses innerHTML.
 *
 * Globals defined here:
 *   window.CharacterApi      small fetch helper for the /characters API (app.js uses it too)
 *   window.CharacterCreator  the modal controller class (app.js creates one instance)
 */
(function () {
    'use strict';

    const ID_RE = /^[0-9a-f]{32}$/;
    const SOURCE_FILE_RE = /^source\.(png|jpg|webp)$/;
    const POLL_OPEN_MS = 3000;
    const POLL_CLOSED_MS = 10000;
    const MAX_DESCRIPTION = 500;
    const MAX_NAME = 40;
    const MAX_TUNING_BYTES = 256 * 1024;
    const DELETE_CONFIRM_MS = 4000;
    const NETWORK_MESSAGE = 'Could not reach the server. Is it still running?';
    // The finished candidate job is kept in sessionStorage, so reloading the tab
    // does not lose paid portraits that were not chosen yet. The server keeps
    // candidate images for 24 hours.
    const JOB_STORAGE_KEY = 'character_candidate_job';
    const JOB_MAX_AGE_MS = 24 * 60 * 60 * 1000;
    const TUNING_FORMAT_MESSAGE = 'This file is not an Anime2.5DRig settings export, so it was not imported. '
        + 'Choose the settings file exported from the Anime2.5DRig demo.';
    const TUNING_INVALID_MESSAGE = 'These tuning settings are not valid, so they were not imported.';
    const TUNING_MISMATCH_MESSAGE = 'These tuning settings belong to a different PSD, so they were not imported.';

    // The six image checks from plan B2, in display order.
    const CHECKS = [
        ['single_character', 'One character'],
        ['facing_viewer', 'Facing viewer'],
        ['eyes_open', 'Eyes open'],
        ['mouth_open', 'Mouth open'],
        ['face_unobstructed', 'Face clear'],
        ['plain_background', 'Plain background'],
    ];

    const STATUS_LABELS = {
        queued: 'Queued',
        decomposing: 'Separating layers',
        ready: 'Ready',
        failed: 'Failed',
    };

    const PROVIDER_NAMES = {
        hf_space: 'Hugging Face',
        self_hosted: 'your GPU server',
    };

    // ------------------------------------------------------------------
    // API helper
    // ------------------------------------------------------------------

    class CharacterApiError extends Error {
        constructor(status, message) {
            super(message);
            this.name = 'CharacterApiError';
            this.status = status;
        }
    }

    function detailOf(data) {
        if (!data || typeof data !== 'object') return '';
        const detail = data.detail;
        if (typeof detail === 'string') return detail;
        if (Array.isArray(detail)) {
            return detail
                .map((item) => (item && typeof item.msg === 'string' ? item.msg : ''))
                .filter(Boolean)
                .join('; ');
        }
        return '';
    }

    function fallbackMessage(status) {
        if (status === 404) return 'That character no longer exists.';
        if (status === 409) return 'That is already in progress. Wait for it to finish.';
        if (status === 413) return 'That is too large.';
        if (status === 502) return 'The image service failed. Try again.';
        if (status === 503) return 'The service is not available right now.';
        if (status >= 500) return 'The server had a problem. Try again.';
        return `The request failed (HTTP ${status}).`;
    }

    /**
     * Send one request to the backend and return the parsed JSON body (null for 204).
     * Throws CharacterApiError with a readable English message on any failure:
     * the API's own "detail" text when it sent one.
     */
    async function apiRequest(method, url, body) {
        const init = { method, headers: { Accept: 'application/json' }, cache: 'no-store' };
        if (method !== 'GET' && method !== 'HEAD') {
            init.headers['Content-Type'] = 'application/json';
            if (body !== undefined) {
                init.body = typeof body === 'string' ? body : JSON.stringify(body);
            }
        }
        let res;
        try {
            res = await fetch(url, init);
        } catch (error) {
            // A warning, not an error: polling meets this while the server restarts.
            console.warn(`[Characters] ${method} ${url} failed:`, error);
            throw new CharacterApiError(0, NETWORK_MESSAGE);
        }
        let data = null;
        if (res.status !== 204) {
            const text = await res.text().catch(() => '');
            if (text) {
                try {
                    data = JSON.parse(text);
                } catch (error) {
                    data = null;
                }
            }
        }
        if (!res.ok) {
            const message = detailOf(data) || fallbackMessage(res.status);
            console.warn(`[Characters] ${method} ${url} -> HTTP ${res.status}: ${message}`);
            throw new CharacterApiError(res.status, message);
        }
        return data;
    }

    function isValidId(id) {
        return typeof id === 'string' && ID_RE.test(id);
    }

    function characterUrl(id, suffix = '') {
        if (!isValidId(id)) throw new CharacterApiError(0, 'That is not a valid character.');
        return `/characters/${id}${suffix}`;
    }

    const CharacterApi = {
        CharacterApiError,
        request: apiRequest,
        isValidId,
        async listCharacters() {
            const data = await apiRequest('GET', '/characters');
            return Array.isArray(data) ? data : [];
        },
        getCharacter(id) {
            return apiRequest('GET', characterUrl(id));
        },
        getProviders() {
            return apiRequest('GET', '/characters/providers');
        },
        psdUrl(id) {
            return `/character-files/${id}/layers.psd`;
        },
        settingsUrl(id) {
            return `/character-files/${id}/rig-settings.json`;
        },
        thumbnailUrl(record) {
            if (!record || !isValidId(record.id)) return null;
            if (typeof record.thumbnail_url === 'string' && record.thumbnail_url.startsWith('/character-files/')) {
                return record.thumbnail_url;
            }
            const source = record.files && record.files.source;
            if (typeof source === 'string' && SOURCE_FILE_RE.test(source)) {
                return `/character-files/${record.id}/${source}`;
            }
            return null;
        },
    };

    // ------------------------------------------------------------------
    // Small DOM helpers (textContent only)
    // ------------------------------------------------------------------

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function smallButton(label, onClick, extraClass) {
        const button = el('button', `cc-small-btn${extraClass ? ' ' + extraClass : ''}`, label);
        button.type = 'button';
        button.addEventListener('click', onClick);
        return button;
    }

    function formatDuration(ms) {
        const total = Math.max(0, Math.floor(ms / 1000));
        const minutes = Math.floor(total / 60);
        const seconds = total % 60;
        return `${minutes}:${String(seconds).padStart(2, '0')}`;
    }

    function displayName(record) {
        const name = record && typeof record.name === 'string' ? record.name.trim() : '';
        return name || 'Unnamed character';
    }

    function isWorking(status) {
        return status === 'queued' || status === 'decomposing';
    }

    function safeFileName(name) {
        const cleaned = String(name || '').replace(/[^\w\- ]+/g, '').trim().replace(/\s+/g, '_');
        return cleaned || 'character';
    }

    /** Candidates as the API returns them, keeping only well-formed entries. */
    function validCandidates(list) {
        return Array.isArray(list)
            ? list.filter((c) => c && Number.isInteger(c.index)
                && typeof c.url === 'string' && c.url.startsWith('/character-files/'))
            : [];
    }

    /**
     * What a row shows apart from its status text: rows are rebuilt only when
     * this changes (a different set of buttons, name, thumbnail, checkbox).
     * Badge and detail text are updated in place, so polling does not reset the
     * row's buttons or move the keyboard focus.
     */
    function rowLayout(record) {
        const status = isWorking(record.status) ? 'working' : String(record.status || '');
        return JSON.stringify([
            status,
            displayName(record),
            !!(record.files && record.files.rig_settings),
            !!(record.rig && record.rig.merge_neck),
            CharacterApi.thumbnailUrl(record),
        ]);
    }

    // ------------------------------------------------------------------
    // The modal controller
    // ------------------------------------------------------------------

    class CharacterCreator {
        /**
         * @param {object} options
         * @param {(message: string, opts?: object) => void} options.notify  toast function
         * @param {() => void} options.onCharactersChanged  a character was created, renamed or deleted
         * @param {(id: string) => void} options.onCharacterDeleted
         * @param {(id: string, mergeNeck: boolean) => void} options.onMergeNeckChanged
         * @param {(id: string, settings: object) => (void|Promise<void>)} options.onTuningImported
         *        called after checked settings were stored
         * @param {(id: string) => void} options.onTuningRemoved  the stored tuning was deleted
         * @param {(id: string) => (string|null)} options.activeModelId  the PSD fingerprint of
         *        character `id` if it is on screen (core.modelId), else null
         */
        constructor(options = {}) {
            this.notify = options.notify || ((message) => console.log(`[Characters] ${message}`));
            this.onCharactersChanged = options.onCharactersChanged || (() => {});
            this.onCharacterDeleted = options.onCharacterDeleted || (() => {});
            this.onMergeNeckChanged = options.onMergeNeckChanged || (() => {});
            this.onTuningImported = options.onTuningImported || (() => {});
            this.onTuningRemoved = options.onTuningRemoved || (() => {});
            this.activeModelId = options.activeModelId || (() => null);

            const byId = (id) => document.getElementById(id);
            this.el = {
                modal: byId('character-modal'),
                openBtn: byId('create-character-btn'),
                closeBtn: byId('cc-close-btn'),
                steps: {
                    describe: byId('cc-step-describe'),
                    choose: byId('cc-step-choose'),
                    wait: byId('cc-step-wait'),
                },
                description: byId('cc-description'),
                descriptionCount: byId('cc-description-count'),
                providerRadios: Array.from(document.querySelectorAll('input[name="cc-provider"]')),
                privacyNote: byId('cc-privacy-note'),
                describeError: byId('cc-describe-error'),
                generateBtn: byId('cc-generate-btn'),
                generateLabel: byId('cc-generate-label'),
                generateProgress: byId('cc-generate-progress'),
                generateProgressText: byId('cc-generate-progress-text'),
                candidates: byId('cc-candidates'),
                chooseProvider: byId('cc-choose-provider'),
                name: byId('cc-name'),
                chooseError: byId('cc-choose-error'),
                backBtn: byId('cc-back-btn'),
                createBtn: byId('cc-create-btn'),
                waitSpinner: byId('cc-wait-spinner'),
                waitName: byId('cc-wait-name'),
                waitStatus: byId('cc-wait-status'),
                waitElapsed: byId('cc-wait-elapsed'),
                waitRetryBtn: byId('cc-wait-retry-btn'),
                newBtn: byId('cc-new-btn'),
                waitCloseBtn: byId('cc-wait-close-btn'),
                list: byId('cc-list'),
                listEmpty: byId('cc-list-empty'),
                listError: byId('cc-list-error'),
                tuningInput: byId('cc-tuning-input'),
            };

            this.isOpen = false;
            this.step = 'describe';
            this.generating = false;
            this.generateStartedAt = 0;
            this.generateTimer = null;
            this.creating = false;
            this.job = null;            // {id, candidates}
            this.selectedIndex = null;
            this.waitId = null;
            this.waitStartedAt = 0;
            this.waitEndedAt = 0;
            this.elapsedTimer = null;
            this.polls = new Map();     // id -> {timer, busy, since}
            this.announced = new Map(); // id -> last terminal status announced
            this.records = new Map();   // id -> latest record (full or summary)
            this.renamingId = null;
            this.tuningTargetId = null;
            this.listRunning = null;
            this.listAgain = false;
            this.backdropPointerDown = false;
            // Row state lives here, not in the row's DOM, so rebuilding a row never
            // loses it: id -> timer of the "Click again to delete" state, and
            // id -> Set of row actions in flight ('delete', 'retry', 'merge', 'import', 'untune').
            this.deleteArmed = new Map();
            this.busy = new Map();
            this.rowLayouts = new WeakMap(); // <li> -> rowLayout() of the record it was built from
            // While portraits are being generated, leaving the page would lose them
            // (only this page learns the job id): ask first.
            this._onBeforeUnload = (event) => {
                if (!this.generating) return;
                event.preventDefault();
                event.returnValue = '';
            };

            this._bind();
            this._updateDescriptionCount();
            this._updatePrivacyNote();
            this._restoreJob();
        }

        // ---------------- public API ----------------

        /** Open the modal. */
        open() {
            if (!this.el.modal) return;
            this.el.modal.classList.remove('hidden');
            this.isOpen = true;
            this._showStep(this.step);
            this._loadProviders();
            this.refreshList();
            this._reschedulePolls();
            if (this.step === 'describe' && !this.generating) {
                this.el.description?.focus();
            }
        }

        /** Close the modal. Jobs keep running; polling slows to every 10 s. */
        close() {
            if (!this.el.modal) return;
            this.el.modal.classList.add('hidden');
            this.isOpen = false;
            this._stopElapsedTimer();
            this._cancelRename();
        }

        /**
         * Start watching every character in a list of summaries that is still
         * being made (called by app.js at start-up with GET /characters).
         */
        start(summaries) {
            if (!Array.isArray(summaries)) return;
            for (const summary of summaries) {
                if (!summary || !isValidId(summary.id)) continue;
                if (!this.records.has(summary.id)) this.records.set(summary.id, summary);
                if (isWorking(summary.status)) this.watch(summary.id);
            }
        }

        /** Poll one character until it is ready or failed (one timer per character). */
        watch(id, since = Date.now()) {
            if (!isValidId(id) || this.polls.has(id)) return;
            this.polls.set(id, { timer: null, busy: false, since });
            this._schedulePoll(id, this._pollDelay());
        }

        unwatch(id) {
            const entry = this.polls.get(id);
            if (!entry) return;
            clearTimeout(entry.timer);
            this.polls.delete(id);
        }

        // ---------------- binding ----------------

        _bind() {
            const e = this.el;
            e.openBtn?.addEventListener('click', () => this.open());
            e.closeBtn?.addEventListener('click', () => this.close());
            e.waitCloseBtn?.addEventListener('click', () => this.close());
            e.modal?.addEventListener('mousedown', (event) => {
                this.backdropPointerDown = event.target === e.modal;
            });
            e.modal?.addEventListener('click', (event) => {
                if (event.target === e.modal && this.backdropPointerDown) this.close();
                this.backdropPointerDown = false;
            });
            e.description?.addEventListener('input', () => {
                this._updateDescriptionCount();
                if (!this.generating) this._setError('describe', '');
            });
            e.providerRadios.forEach((radio) => {
                radio.addEventListener('change', () => this._updatePrivacyNote());
            });
            e.generateBtn?.addEventListener('click', () => this._generate());
            e.name?.addEventListener('input', () => this._updateCreateState());
            e.name?.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    this._create();
                }
            });
            e.backBtn?.addEventListener('click', () => {
                this._setError('choose', '');
                this._showStep('describe');
                e.description?.focus();
            });
            e.createBtn?.addEventListener('click', () => this._create());
            e.newBtn?.addEventListener('click', () => this._resetToDescribe());
            e.waitRetryBtn?.addEventListener('click', () => {
                if (this.waitId) this._retry(this.waitId, e.waitRetryBtn);
            });
            e.tuningInput?.addEventListener('change', () => this._onTuningFile());
        }

        // ---------------- steps ----------------

        _showStep(name) {
            this.step = name;
            for (const [key, section] of Object.entries(this.el.steps)) {
                section?.classList.toggle('hidden', key !== name);
            }
            if (name === 'wait' && this.isOpen) {
                this._startElapsedTimer();
            } else {
                this._stopElapsedTimer();
            }
        }

        _setError(step, message) {
            const target = step === 'choose' ? this.el.chooseError : this.el.describeError;
            if (!target) return;
            target.textContent = message || '';
            target.classList.toggle('hidden', !message);
        }

        _resetToDescribe() {
            this.waitId = null;
            this.job = null;
            this._saveJob();
            this.selectedIndex = null;
            if (this.el.description) this.el.description.value = '';
            if (this.el.name) this.el.name.value = '';
            this.el.candidates?.replaceChildren();
            this._updateDescriptionCount();
            this._setError('describe', '');
            this._setError('choose', '');
            this._showStep('describe');
            this.el.description?.focus();
        }

        _updateDescriptionCount() {
            if (!this.el.description || !this.el.descriptionCount) return;
            this.el.descriptionCount.textContent = String(this.el.description.value.length);
        }

        _selectedProvider() {
            const checked = this.el.providerRadios.find((radio) => radio.checked && !radio.disabled);
            return checked ? checked.value : 'hf_space';
        }

        _updatePrivacyNote() {
            const provider = this._selectedProvider();
            this.el.privacyNote?.classList.toggle('hidden', provider !== 'hf_space');
            if (this.el.chooseProvider) {
                this.el.chooseProvider.textContent =
                    `Layer separation runs on ${PROVIDER_NAMES[provider] || provider}.`;
            }
        }

        async _loadProviders() {
            let data;
            try {
                data = await CharacterApi.getProviders();
            } catch (error) {
                console.warn('[Characters] Could not load the provider list:', error.message);
                return;
            }
            if (!data || typeof data !== 'object') return;
            for (const radio of this.el.providerRadios) {
                const info = data[radio.value];
                const configured = !!(info && info.configured);
                radio.disabled = !configured;
                radio.closest('label')?.classList.toggle('disabled', !configured);
                const state = document.querySelector(`[data-provider-state="${radio.value}"]`);
                if (state) {
                    let text = '';
                    if (!configured) {
                        text = radio.value === 'self_hosted'
                            ? '(not configured: set SEETHROUGH_URL in .env)'
                            : '(not configured)';
                    } else if (radio.value === 'hf_space' && info.authenticated === false) {
                        text = '(no HF_TOKEN: smaller anonymous quota)';
                    }
                    state.textContent = text;
                }
            }
            if (!this.el.providerRadios.some((radio) => radio.checked && !radio.disabled)) {
                const first = this.el.providerRadios.find((radio) => !radio.disabled);
                if (first) first.checked = true;
            }
            this._updatePrivacyNote();
        }

        // ---------------- step 1: generate ----------------

        async _generate() {
            if (this.generating) return;
            const description = (this.el.description?.value || '').trim();
            if (!description) {
                this._setError('describe', 'Describe the character first (up to 500 characters).');
                this.el.description?.focus();
                return;
            }
            if (description.length > MAX_DESCRIPTION) {
                this._setError('describe', 'The description can be at most 500 characters.');
                return;
            }
            this._setError('describe', '');
            this._setGenerating(true);
            try {
                const data = await CharacterApi.request('POST', '/characters/candidates', { description });
                const candidates = validCandidates(data && data.candidates);
                if (!data || typeof data.job_id !== 'string' || candidates.length === 0) {
                    throw new CharacterApiError(0, 'The server returned no portraits. Try again.');
                }
                this.job = { id: data.job_id, candidates };
                this._saveJob();
                this.selectedIndex = null;
                if (this.el.name) this.el.name.value = '';
                this._setError('choose', '');
                this._renderCandidates();
                this._showStep('choose');
                this._updateCreateState();
                if (this.isOpen) {
                    this.el.candidates?.querySelector('.cc-candidate')?.focus();
                } else {
                    this.notify('Your character portraits are ready to choose from.', {
                        kind: 'info',
                        durationMs: 15000,
                        action: { label: 'Choose', onClick: () => this.open() },
                    });
                }
            } catch (error) {
                const message = error && error.message ? error.message : 'Generating the portraits failed.';
                this._setError('describe', message);
                if (!this.isOpen) this.notify(message, { kind: 'error', durationMs: 10000 });
            } finally {
                this._setGenerating(false);
            }
        }

        _setGenerating(on) {
            this.generating = on;
            if (on) window.addEventListener('beforeunload', this._onBeforeUnload);
            else window.removeEventListener('beforeunload', this._onBeforeUnload);
            const e = this.el;
            if (e.generateBtn) e.generateBtn.disabled = on;
            if (e.description) e.description.readOnly = on;
            if (e.generateLabel) e.generateLabel.textContent = on ? 'Generating…' : '✨ Generate';
            e.generateProgress?.classList.toggle('hidden', !on);
            clearInterval(this.generateTimer);
            this.generateTimer = null;
            if (on) {
                this.generateStartedAt = Date.now();
                const tick = () => {
                    const seconds = Math.floor((Date.now() - this.generateStartedAt) / 1000);
                    if (e.generateProgressText) {
                        e.generateProgressText.textContent =
                            `Generating portraits and checking them… ${seconds} s (this usually takes 10–20 s)`;
                    }
                };
                tick();
                this.generateTimer = setInterval(tick, 1000);
            }
        }

        /** Keep the finished candidate job (or its absence) in sessionStorage. */
        _saveJob() {
            try {
                if (this.job) {
                    sessionStorage.setItem(JOB_STORAGE_KEY, JSON.stringify({
                        id: this.job.id,
                        candidates: this.job.candidates,
                        savedAt: Date.now(),
                    }));
                } else {
                    sessionStorage.removeItem(JOB_STORAGE_KEY);
                }
            } catch (error) {
                // Storage can be unavailable (privacy settings); the job then lives in memory only.
            }
        }

        /** After a reload: offer the portraits of a job that was not turned into a character yet. */
        _restoreJob() {
            let data = null;
            try {
                data = JSON.parse(sessionStorage.getItem(JOB_STORAGE_KEY) || 'null');
            } catch (error) {
                data = null;
            }
            if (!data) return;
            const candidates = validCandidates(data.candidates);
            const age = Date.now() - Number(data.savedAt);
            if (typeof data.id !== 'string' || !data.id || candidates.length === 0 || !(age >= 0 && age < JOB_MAX_AGE_MS)) {
                this._saveJob();
                return;
            }
            this.job = { id: data.id, candidates };
            this.selectedIndex = null;
            this._renderCandidates();
            this.step = 'choose';
            this._updateCreateState();
        }

        // ---------------- step 2: choose ----------------

        _renderCandidates() {
            const container = this.el.candidates;
            if (!container) return;
            const nodes = (this.job ? this.job.candidates : []).map((candidate, position) => {
                const card = el('button', 'cc-candidate');
                card.type = 'button';
                card.setAttribute('role', 'radio');
                card.setAttribute('aria-checked', 'false');
                card.dataset.index = String(candidate.index);

                const img = el('img');
                img.src = candidate.url;
                img.alt = `Portrait ${position + 1}`;
                img.decoding = 'async';

                card.append(img, this._buildChips(candidate.checks));
                card.addEventListener('click', () => this._selectCandidate(candidate.index));
                return card;
            });
            container.replaceChildren(...nodes);
        }

        _buildChips(checks) {
            const chips = el('div', 'cc-chips');
            if (!checks || typeof checks !== 'object') {
                const chip = el('span', 'cc-chip cc-chip-unknown', 'not checked');
                chip.title = 'The automatic check did not run for this portrait.';
                chips.appendChild(chip);
                return chips;
            }
            const note = typeof checks.note === 'string' ? checks.note.trim() : '';
            for (const [key, label] of CHECKS) {
                const value = checks[key];
                let chip;
                if (value === true) {
                    chip = el('span', 'cc-chip cc-chip-ok', `✓ ${label}`);
                } else if (value === false) {
                    chip = el('span', 'cc-chip cc-chip-warn', `⚠ ${label}`);
                } else {
                    chip = el('span', 'cc-chip cc-chip-unknown', `? ${label}`);
                }
                chip.title = note || (value === false ? 'Possible problem' : label);
                chips.appendChild(chip);
            }
            return chips;
        }

        _selectCandidate(index) {
            this.selectedIndex = index;
            this.el.candidates?.querySelectorAll('.cc-candidate').forEach((card) => {
                const selected = card.dataset.index === String(index);
                card.classList.toggle('selected', selected);
                card.setAttribute('aria-checked', selected ? 'true' : 'false');
            });
            this._setError('choose', '');
            this._updateCreateState();
            if (this.el.name && !this.el.name.value.trim()) this.el.name.focus();
        }

        _updateCreateState() {
            if (!this.el.createBtn) return;
            const name = (this.el.name?.value || '').trim();
            this.el.createBtn.disabled = this.creating || this.selectedIndex === null
                || !this.job || name.length === 0 || name.length > MAX_NAME;
        }

        async _create() {
            if (this.creating || !this.job) return;
            const name = (this.el.name?.value || '').trim();
            if (this.selectedIndex === null) {
                this._setError('choose', 'Choose one of the portraits first.');
                return;
            }
            if (!name || name.length > MAX_NAME) {
                this._setError('choose', 'Give the character a name (1 to 40 characters).');
                this.el.name?.focus();
                return;
            }
            const provider = this._selectedProvider();
            this.creating = true;
            this._updateCreateState();
            if (this.el.createBtn) this.el.createBtn.textContent = 'Creating…';
            this._setError('choose', '');
            try {
                const summary = await CharacterApi.request('POST', '/characters', {
                    job_id: this.job.id,
                    index: this.selectedIndex,
                    name,
                    provider,
                });
                if (!summary || !isValidId(summary.id)) {
                    throw new CharacterApiError(0, 'The server did not return the new character.');
                }
                this.records.set(summary.id, summary);
                this.announced.delete(summary.id);
                this.job = null;
                this._saveJob();
                this.selectedIndex = null;
                this.el.candidates?.replaceChildren();
                if (this.el.name) this.el.name.value = '';
                this._beginWait(summary.id, displayName(summary));
                this.watch(summary.id);
                this.refreshList();
                this.onCharactersChanged();
            } catch (error) {
                this._setError('choose', error && error.message ? error.message : 'Creating the character failed.');
            } finally {
                this.creating = false;
                if (this.el.createBtn) this.el.createBtn.textContent = 'Create';
                this._updateCreateState();
            }
        }

        // ---------------- step 3: wait ----------------

        _beginWait(id, name) {
            this.waitId = id;
            this.waitStartedAt = Date.now();
            this.waitEndedAt = 0;
            const e = this.el;
            if (e.waitName) e.waitName.textContent = name;
            if (e.waitStatus) e.waitStatus.textContent = 'Queued';
            e.waitStatus?.classList.remove('cc-wait-failed');
            e.waitSpinner?.classList.remove('hidden');
            e.waitRetryBtn?.classList.add('hidden');
            if (e.waitRetryBtn) e.waitRetryBtn.disabled = false;
            e.newBtn?.classList.remove('hidden');
            this._showStep('wait');
            this._tickElapsed();
        }

        _updateWait(record) {
            if (!record || record.id !== this.waitId) return;
            const e = this.el;
            if (e.waitName) e.waitName.textContent = displayName(record);
            const status = record.status;
            let text;
            if (status === 'ready') {
                text = 'Ready! It is now in the avatar menu under “My Characters”.';
            } else if (status === 'failed') {
                text = record.error || record.status_detail || 'Making this character failed.';
            } else {
                text = record.status_detail || STATUS_LABELS[status] || 'Working…';
            }
            if (e.waitStatus) e.waitStatus.textContent = text;
            const done = status === 'ready' || status === 'failed';
            e.waitStatus?.classList.toggle('cc-wait-failed', status === 'failed');
            e.waitSpinner?.classList.toggle('hidden', done);
            e.waitRetryBtn?.classList.toggle('hidden', status !== 'failed');
            if (e.waitRetryBtn) e.waitRetryBtn.disabled = false;
            if (done && !this.waitEndedAt) this.waitEndedAt = Date.now();
            if (!done) this.waitEndedAt = 0;
            this._tickElapsed();
        }

        _startElapsedTimer() {
            if (this.elapsedTimer) return;
            this._tickElapsed();
            this.elapsedTimer = setInterval(() => this._tickElapsed(), 1000);
        }

        _stopElapsedTimer() {
            clearInterval(this.elapsedTimer);
            this.elapsedTimer = null;
        }

        _tickElapsed() {
            if (!this.el.waitElapsed || !this.waitStartedAt) return;
            const end = this.waitEndedAt || Date.now();
            this.el.waitElapsed.textContent = formatDuration(end - this.waitStartedAt);
        }

        // ---------------- polling ----------------

        _pollDelay() {
            return this.isOpen ? POLL_OPEN_MS : POLL_CLOSED_MS;
        }

        _schedulePoll(id, delay) {
            const entry = this.polls.get(id);
            if (!entry) return;
            clearTimeout(entry.timer);
            entry.timer = setTimeout(() => this._poll(id), delay);
        }

        _reschedulePolls() {
            for (const [id, entry] of this.polls) {
                if (!entry.busy) this._schedulePoll(id, this._pollDelay());
            }
        }

        async _poll(id) {
            const entry = this.polls.get(id);
            if (!entry) return;
            entry.timer = null;
            if (entry.busy) return;
            entry.busy = true;
            let record = null;
            let gone = false;
            try {
                record = await CharacterApi.getCharacter(id);
            } catch (error) {
                if (error && error.status === 404) gone = true;
            } finally {
                entry.busy = false;
            }
            if (this.polls.get(id) !== entry) return; // unwatched meanwhile
            if (gone) {
                this.unwatch(id);
                this._forget(id);
                return;
            }
            if (record && isValidId(record.id)) {
                this._onRecord(record);
                if (record.status === 'ready' || record.status === 'failed') {
                    this.unwatch(id);
                    this._announce(record);
                    return;
                }
            }
            this._schedulePoll(id, this._pollDelay());
        }

        _onRecord(record) {
            this.records.set(record.id, record);
            this._updateWait(record);
            this._replaceRow(record);
        }

        _announce(record) {
            if (this.announced.get(record.id) === record.status) return;
            this.announced.set(record.id, record.status);
            if (record.status === 'ready') {
                if (typeof window.onCharacterReady === 'function') {
                    try {
                        const result = window.onCharacterReady(record.id);
                        if (result && typeof result.catch === 'function') {
                            result.catch((error) => console.error('[Characters] onCharacterReady failed:', error));
                        }
                    } catch (error) {
                        console.error('[Characters] onCharacterReady failed:', error);
                    }
                } else {
                    this.notify(`“${displayName(record)}” is ready.`, { kind: 'success', durationMs: 10000 });
                }
            } else if (record.status === 'failed') {
                const reason = record.error || record.status_detail || 'Something went wrong.';
                this.notify(`“${displayName(record)}” could not be made: ${reason}`, {
                    kind: 'error',
                    durationMs: 15000,
                });
            }
        }

        _forget(id) {
            this.records.delete(id);
            this.announced.delete(id);
            this._disarmDelete(id);
            this.busy.delete(id);
            this._rowOf(id)?.remove();
            this._updateListEmpty();
            if (this.waitId === id) this._resetToDescribe();
        }

        // ---------------- "My characters" list ----------------

        /** Reload the list (GET /characters plus each character's full record). */
        refreshList() {
            if (this.listRunning) {
                this.listAgain = true;
                return this.listRunning;
            }
            this.listRunning = (async () => {
                do {
                    this.listAgain = false;
                    await this._loadList();
                } while (this.listAgain);
            })().finally(() => {
                this.listRunning = null;
            });
            return this.listRunning;
        }

        async _loadList() {
            let summaries;
            try {
                summaries = await CharacterApi.listCharacters();
            } catch (error) {
                if (this.el.listError) {
                    this.el.listError.textContent = `The character list could not be loaded: ${error.message}`;
                    this.el.listError.classList.remove('hidden');
                }
                return;
            }
            this.el.listError?.classList.add('hidden');
            const valid = summaries.filter((s) => s && isValidId(s.id));
            const records = await Promise.all(valid.map((summary) => (
                CharacterApi.getCharacter(summary.id).catch(() => null)
            )));
            const list = valid.map((summary, i) => {
                const full = records[i];
                return full && full.id === summary.id ? Object.assign({ thumbnail_url: summary.thumbnail_url }, full) : summary;
            });
            const ids = new Set(list.map((r) => r.id));
            for (const id of Array.from(this.records.keys())) {
                if (!ids.has(id)) this.records.delete(id);
            }
            for (const record of list) {
                this.records.set(record.id, record);
                if (isWorking(record.status)) this.watch(record.id);
                this._updateWait(record);
            }
            this._renderList(list);
        }

        /**
         * Show `list` in order. A row whose layout did not change (and the row
         * being renamed) is kept and updated in place; rows stay attached unless
         * they must move, so the keyboard focus and a pending "Click again to
         * delete" survive a refresh.
         */
        _renderList(list) {
            const container = this.el.list;
            if (!container) return;
            const restoreFocus = this._captureFocus();
            const existing = new Map();
            container.querySelectorAll('li[data-id]').forEach((li) => existing.set(li.dataset.id, li));
            const rows = list.map((record) => {
                const old = existing.get(record.id);
                if (old && this._canKeepRow(old, record)) {
                    this._updateRowStatus(old, record);
                    return old;
                }
                return this._buildRow(record);
            });
            const keep = new Set(rows);
            for (const child of Array.from(container.children)) {
                if (!keep.has(child)) child.remove();
            }
            let cursor = container.firstElementChild;
            for (const row of rows) {
                if (row === cursor) {
                    cursor = cursor.nextElementSibling;
                } else {
                    container.insertBefore(row, cursor);
                }
            }
            restoreFocus();
            this._updateListEmpty();
        }

        _updateListEmpty() {
            const empty = !this.el.list || this.el.list.children.length === 0;
            this.el.listEmpty?.classList.toggle('hidden', !empty);
        }

        _rowOf(id) {
            return this.el.list?.querySelector(`li[data-id="${id}"]`) || null;
        }

        _canKeepRow(row, record) {
            return record.id === this.renamingId || this.rowLayouts.get(row) === rowLayout(record);
        }

        /** Update the row of `record`: in place when its layout is unchanged, else rebuild it. */
        _replaceRow(record) {
            const old = this._rowOf(record.id);
            if (!old) return;
            if (this._canKeepRow(old, record)) {
                this._updateRowStatus(old, record);
                return;
            }
            this._swapRow(old, this._buildRow(record));
        }

        /** Badge and detail text, in place. */
        _updateRowStatus(row, record) {
            const badge = row.querySelector('.cc-badge');
            if (badge) {
                badge.className = `cc-badge cc-badge-${record.status}`;
                badge.textContent = STATUS_LABELS[record.status] || String(record.status || '');
            }
            const detail = row.querySelector('.cc-item-detail');
            if (detail) this._fillDetail(detail, record);
        }

        /** Replace a row, moving the keyboard focus to the same control of the new row. */
        _swapRow(old, fresh) {
            const restoreFocus = this._captureFocus();
            old.replaceWith(fresh);
            restoreFocus();
        }

        /**
         * Remember which row control has the focus; the returned function puts the
         * focus back on that control (same row id and data-action) if a rebuild lost it.
         */
        _captureFocus() {
            const active = document.activeElement;
            const row = active && this.el.list && this.el.list.contains(active) && active.closest
                ? active.closest('li[data-id]')
                : null;
            const action = active && active.dataset ? active.dataset.action : null;
            if (!row || !action) return () => {};
            const id = row.dataset.id;
            return () => {
                if (document.activeElement === active && active.isConnected) return;
                const target = this._rowOf(id)?.querySelector(`[data-action="${action}"]`);
                if (target && typeof target.focus === 'function') target.focus();
            };
        }

        // ---------------- row actions in flight ----------------

        _isBusy(id, action) {
            const set = this.busy.get(id);
            return !!(set && set.has(action));
        }

        _setBusy(id, action, on) {
            let set = this.busy.get(id);
            if (on) {
                if (!set) this.busy.set(id, (set = new Set()));
                set.add(action);
            } else if (set) {
                set.delete(action);
                if (set.size === 0) this.busy.delete(id);
            }
            this._repaint(id);
        }

        _repaint(id) {
            const row = this._rowOf(id);
            if (row) this._paintControls(row, id);
        }

        /** Apply the in-flight and delete-confirm state of character `id` to its row's controls. */
        _paintControls(row, id) {
            const control = (action) => row.querySelector(`[data-action="${action}"]`);
            const del = control('delete');
            if (del) {
                const deleting = this._isBusy(id, 'delete');
                const armed = !deleting && this.deleteArmed.has(id);
                del.disabled = deleting;
                del.dataset.confirm = armed ? '1' : '';
                del.textContent = deleting ? 'Deleting…' : armed ? 'Click again to delete' : 'Delete';
                del.classList.toggle('cc-danger', deleting || armed);
            }
            const retry = control('retry');
            if (retry) retry.disabled = this._isBusy(id, 'retry');
            const merge = control('merge');
            if (merge) merge.disabled = this._isBusy(id, 'merge');
            const importBtn = control('import');
            if (importBtn) {
                const checking = this._isBusy(id, 'import');
                importBtn.disabled = checking;
                importBtn.textContent = checking ? 'Checking…' : 'Import tuning…';
            }
            const untune = control('untune');
            if (untune) {
                const removing = this._isBusy(id, 'untune');
                untune.disabled = removing;
                untune.textContent = removing ? 'Removing…' : 'Remove tuning';
            }
        }

        _fillDetail(detail, record) {
            let text = '';
            if (record.status === 'failed') {
                text = record.error || record.status_detail || '';
            } else if (isWorking(record.status)) {
                text = record.status_detail || '';
            } else if (record.status === 'ready') {
                const tuned = record.files && record.files.rig_settings;
                text = tuned ? 'Custom tuning imported.' : '';
            }
            detail.textContent = text;
            detail.classList.toggle('cc-item-error', record.status === 'failed');
            detail.classList.toggle('hidden', !text);
        }

        _buildRow(record) {
            const id = record.id;
            const status = record.status;
            const li = el('li', 'cc-item');
            li.dataset.id = id;

            const thumbUrl = CharacterApi.thumbnailUrl(record);
            let thumb;
            if (thumbUrl) {
                thumb = el('img', 'cc-thumb');
                thumb.src = thumbUrl;
                thumb.alt = '';
                thumb.decoding = 'async';
            } else {
                thumb = el('div', 'cc-thumb');
            }

            const main = el('div', 'cc-item-main');
            const title = el('div', 'cc-item-title');
            title.append(
                el('span', 'cc-item-name', displayName(record)),
                el('span', `cc-badge cc-badge-${status}`, STATUS_LABELS[status] || String(status || '')),
            );
            const detail = el('div', 'cc-item-detail');
            this._fillDetail(detail, record);

            const actions = el('div', 'cc-item-actions');
            const renameBtn = smallButton('Rename', () => this._startRename(id));
            renameBtn.dataset.action = 'rename';
            renameBtn.setAttribute('aria-label', `Rename ${displayName(record)}`);
            actions.appendChild(renameBtn);

            if (status === 'failed') {
                const retryBtn = smallButton('Retry', () => this._retry(id, retryBtn));
                retryBtn.dataset.action = 'retry';
                actions.appendChild(retryBtn);
            }

            if (status === 'ready') {
                const mergeLabel = el('label', 'cc-check');
                const merge = el('input');
                merge.type = 'checkbox';
                merge.className = 'cc-merge-neck';
                merge.dataset.action = 'merge';
                merge.checked = !!(record.rig && record.rig.merge_neck);
                merge.addEventListener('change', () => this._setMergeNeck(id, merge));
                mergeLabel.append(merge, el('span', null, 'Fix neck seam'));
                mergeLabel.title = 'Merges the neck into the body layer. Use it when a seam shows at the neck as the head turns.';

                const download = el('a', 'cc-small-btn', 'Download PSD');
                download.dataset.action = 'download';
                download.href = CharacterApi.psdUrl(id);
                download.setAttribute('download', `${safeFileName(record.name)}-layers.psd`);

                const importBtn = smallButton('Import tuning…', () => this._startImport(id));
                importBtn.dataset.action = 'import';
                importBtn.setAttribute('aria-label', `Import tuning for ${displayName(record)}`);

                actions.append(mergeLabel, download, importBtn);

                if (record.files && record.files.rig_settings) {
                    const untuneBtn = smallButton('Remove tuning', () => this._removeTuning(id));
                    untuneBtn.dataset.action = 'untune';
                    untuneBtn.setAttribute('aria-label', `Remove the imported tuning of ${displayName(record)}`);
                    untuneBtn.title = 'Delete the imported tuning file; the character then uses the default rig settings.';
                    actions.appendChild(untuneBtn);
                }
            }

            const deleteBtn = smallButton('Delete', () => this._onDeleteClick(id), 'cc-delete-btn');
            deleteBtn.dataset.action = 'delete';
            deleteBtn.setAttribute('aria-label', `Delete ${displayName(record)}`);
            actions.appendChild(deleteBtn);

            main.append(title, detail, actions);
            li.append(thumb, main);
            this._paintControls(li, id);
            this.rowLayouts.set(li, rowLayout(record));
            return li;
        }

        // ---------------- rename ----------------

        _startRename(id) {
            if (this.renamingId && this.renamingId !== id) this._cancelRename();
            const li = this.el.list?.querySelector(`li[data-id="${id}"]`);
            if (!li || li.querySelector('.cc-rename')) return;
            const record = this.records.get(id) || { id };
            this.renamingId = id;

            const title = li.querySelector('.cc-item-title');
            const form = el('div', 'cc-rename');
            const input = el('input', 'cc-rename-input');
            input.type = 'text';
            input.maxLength = MAX_NAME;
            input.value = typeof record.name === 'string' ? record.name : '';
            input.setAttribute('aria-label', 'New name');
            const save = smallButton('Save', () => this._saveRename(id, input, save));
            const cancel = smallButton('Cancel', () => this._cancelRename());
            // When the rename ends, the focus returns to the row's Rename button.
            input.dataset.action = 'rename';
            save.dataset.action = 'rename';
            cancel.dataset.action = 'rename';
            input.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    this._saveRename(id, input, save);
                } else if (event.key === 'Escape') {
                    // Cancel the rename only; do not let Escape close the modal.
                    event.preventDefault();
                    event.stopPropagation();
                    this._cancelRename();
                }
            });
            form.append(input, save, cancel);
            if (title) {
                title.classList.add('hidden');
                title.after(form);
            } else {
                li.prepend(form);
            }
            input.focus();
            input.select();
        }

        _cancelRename() {
            const id = this.renamingId;
            this.renamingId = null;
            if (!id) return;
            const record = this.records.get(id);
            const li = this._rowOf(id);
            if (li && record) this._swapRow(li, this._buildRow(record));
        }

        async _saveRename(id, input, saveBtn) {
            const name = input.value.trim();
            const record = this.records.get(id) || { id };
            if (!name || name.length > MAX_NAME) {
                this.notify('A name needs 1 to 40 characters.', { kind: 'error' });
                input.focus();
                return;
            }
            if (name === record.name) {
                this._cancelRename();
                return;
            }
            saveBtn.disabled = true;
            input.disabled = true;
            try {
                const summary = await CharacterApi.request('PATCH', characterUrl(id), { name });
                const updated = Object.assign({}, record, { name: summary && typeof summary.name === 'string' ? summary.name : name });
                this.records.set(id, updated);
                this.renamingId = null;
                const li = this._rowOf(id);
                if (li) this._swapRow(li, this._buildRow(updated));
                if (this.waitId === id && this.el.waitName) this.el.waitName.textContent = displayName(updated);
                this.onCharactersChanged();
            } catch (error) {
                this.notify(`Renaming failed: ${error.message}`, { kind: 'error' });
                saveBtn.disabled = false;
                input.disabled = false;
                input.focus();
            }
        }

        // ---------------- delete ----------------

        /** Two clicks within DELETE_CONFIRM_MS delete; the armed state survives row rebuilds. */
        async _onDeleteClick(id) {
            if (this._isBusy(id, 'delete')) return;
            if (!this.deleteArmed.has(id)) {
                const timer = setTimeout(() => {
                    if (this.deleteArmed.get(id) !== timer) return;
                    this.deleteArmed.delete(id);
                    this._repaint(id);
                }, DELETE_CONFIRM_MS);
                this.deleteArmed.set(id, timer);
                this._repaint(id);
                return;
            }
            this._disarmDelete(id);
            const record = this.records.get(id) || { id };
            this._setBusy(id, 'delete', true);
            try {
                await CharacterApi.request('DELETE', characterUrl(id));
            } catch (error) {
                if (!error || error.status !== 404) {
                    this.notify(`Deleting failed: ${error.message}`, { kind: 'error' });
                    this._setBusy(id, 'delete', false);
                    return;
                }
            }
            this.unwatch(id);   // _forget() below also clears the busy state
            if (this.renamingId === id) this.renamingId = null;
            this._forget(id);
            this.notify(`Deleted “${displayName(record)}”.`, { kind: 'info', durationMs: 4000 });
            try {
                this.onCharacterDeleted(id);
            } catch (error) {
                console.error('[Characters] onCharacterDeleted failed:', error);
            }
            this.onCharactersChanged();
        }

        _disarmDelete(id) {
            const timer = this.deleteArmed.get(id);
            if (timer === undefined) return;
            clearTimeout(timer);
            this.deleteArmed.delete(id);
            this._repaint(id);
        }

        // ---------------- retry ----------------

        async _retry(id, button) {
            const inRow = button !== this.el.waitRetryBtn;
            if (inRow && this._isBusy(id, 'retry')) return;
            if (inRow) this._setBusy(id, 'retry', true);
            else if (button) button.disabled = true;
            const record = this.records.get(id) || { id };
            try {
                const summary = await CharacterApi.request('POST', characterUrl(id, '/retry'));
                const updated = Object.assign({}, record, summary || {}, {
                    status: (summary && summary.status) || 'queued',
                    error: null,
                    error_kind: null,
                    status_detail: null,
                });
                this.records.set(id, updated);
                this.announced.delete(id);
                if (this.waitId === id || button === this.el.waitRetryBtn) {
                    this._beginWait(id, displayName(updated));
                }
                this.unwatch(id);
                this.watch(id);
                if (inRow) this._setBusy(id, 'retry', false);
                this._replaceRow(updated);
            } catch (error) {
                this.notify(`Retry failed: ${error.message}`, { kind: 'error' });
                if (inRow) this._setBusy(id, 'retry', false);
                else if (button) button.disabled = false;
            }
        }

        // ---------------- "Fix neck seam" ----------------

        async _setMergeNeck(id, checkbox) {
            const value = checkbox.checked;
            if (this._isBusy(id, 'merge')) {
                checkbox.checked = !value;
                return;
            }
            // The record holds the new value while the request runs, so a rebuilt
            // row shows what the user chose; it is put back if the request fails.
            const record = this.records.get(id);
            const before = !!(record && record.rig && record.rig.merge_neck);
            if (record) record.rig = Object.assign({}, record.rig || {}, { merge_neck: value });
            this._setBusy(id, 'merge', true);
            let saved = false;
            try {
                await CharacterApi.request('PATCH', characterUrl(id), { rig: { merge_neck: value } });
                saved = true;
            } catch (error) {
                this.notify(`Changing the neck setting failed: ${error.message}`, { kind: 'error' });
            } finally {
                this._setBusy(id, 'merge', false);
            }
            // The list may have been reloaded meanwhile: set the outcome on the current record.
            const final = saved ? value : before;
            const current = this.records.get(id);
            if (current) current.rig = Object.assign({}, current.rig || {}, { merge_neck: final });
            const box = this._rowOf(id)?.querySelector('[data-action="merge"]');
            if (box) box.checked = final;
            if (current) this._replaceRow(current);
            if (!saved) return;
            try {
                this.onMergeNeckChanged(id, value);
            } catch (error) {
                console.error('[Characters] onMergeNeckChanged failed:', error);
            }
        }

        // ---------------- "Import tuning..." and "Remove tuning" (B8) ----------------

        _startImport(id) {
            if (!this.el.tuningInput || this._isBusy(id, 'import')) return;
            this.tuningTargetId = id;
            this.el.tuningInput.value = '';
            this.el.tuningInput.click();
        }

        async _onTuningFile() {
            const input = this.el.tuningInput;
            const id = this.tuningTargetId;
            this.tuningTargetId = null;
            const file = input && input.files && input.files[0];
            if (!id || !file || this._isBusy(id, 'import')) {
                if (input) input.value = '';
                return;
            }
            this._setBusy(id, 'import', true);
            let settings = null;
            try {
                settings = await this._readTuningFile(file);
                if (settings && !(await this._checkTuning(id, settings))) settings = null;
                if (settings) {
                    try {
                        await CharacterApi.request('PUT', characterUrl(id, '/rig-settings'), settings);
                    } catch (error) {
                        this.notify(`The tuning could not be saved: ${error.message}`, { kind: 'error' });
                        settings = null;
                    }
                }
            } finally {
                if (input) input.value = '';
                this._setBusy(id, 'import', false);
            }
            if (!settings) return;
            const record = this.records.get(id);
            if (record) {
                record.files = Object.assign({}, record.files || {}, { rig_settings: 'rig-settings.json' });
                this._replaceRow(record);
            }
            try {
                await this.onTuningImported(id, settings);
            } catch (error) {
                console.error('[Characters] onTuningImported failed:', error);
            }
        }

        /** The chosen file as a JSON value, or null after telling the user why not. */
        async _readTuningFile(file) {
            if (file.size > MAX_TUNING_BYTES) {
                this.notify('This file is too large to be tuning settings (256 KB at most).', { kind: 'error' });
                return null;
            }
            let text;
            try {
                text = await file.text();
            } catch (error) {
                this.notify('The file could not be read.', { kind: 'error' });
                return null;
            }
            try {
                return JSON.parse(text);
            } catch (error) {
                this.notify('This file is not valid JSON. Choose the settings file exported from the Anime2.5DRig demo.', { kind: 'error' });
                return null;
            }
        }

        /**
         * Check a settings file against character `id` before it is stored, as the
         * player would when loading it: the format, the values, and that it was
         * saved for this character's PSD (RigRuntime.fingerprint of layers.psd).
         * Returns true when it passes; otherwise tells the user and returns false.
         */
        async _checkTuning(id, settings) {
            const Core = window.CharacterRigCore;
            if (!Core || typeof Core.checkSettings !== 'function' || typeof Core.createFingerprint !== 'function') {
                console.error('[Characters] character-rig-core.js is not loaded: tuning files cannot be checked.');
                this.notify('The tuning could not be checked, so it was not imported (a script did not load; reload the page).', { kind: 'error' });
                return false;
            }
            const shape = Core.checkSettings(settings, '', { anyModel: true });
            if (!shape.ok) {
                console.warn(`[Characters] Tuning file refused (${shape.reason}):`, shape.message);
                this.notify(shape.reason === 'format' ? TUNING_FORMAT_MESSAGE : TUNING_INVALID_MESSAGE, {
                    kind: 'error',
                    durationMs: 10000,
                });
                return false;
            }
            let modelId;
            try {
                modelId = await this._psdFingerprint(id, Core);
            } catch (error) {
                this.notify(`The tuning was not imported because it could not be checked: ${error.message}`, {
                    kind: 'error',
                    durationMs: 10000,
                });
                return false;
            }
            const match = Core.checkSettings(settings, modelId);
            if (!match.ok) {
                console.warn(`[Characters] Tuning file refused (${match.reason}):`, match.message);
                this.notify(match.reason === 'model-mismatch' ? TUNING_MISMATCH_MESSAGE
                    : match.reason === 'format' ? TUNING_FORMAT_MESSAGE : TUNING_INVALID_MESSAGE, {
                    kind: 'error',
                    durationMs: 10000,
                });
                return false;
            }
            return true;
        }

        /**
         * RigRuntime.fingerprint of character `id`'s layers.psd: the on-screen
         * player's core.modelId when it shows that character, otherwise computed
         * from the file as it streams in (never held in memory at once).
         */
        async _psdFingerprint(id, Core) {
            let shown = null;
            try {
                shown = this.activeModelId(id);
            } catch (error) {
                shown = null;
            }
            if (typeof shown === 'string' && shown) return shown;
            let res;
            try {
                res = await fetch(CharacterApi.psdUrl(id), { cache: 'no-cache', credentials: 'same-origin' });
            } catch (error) {
                console.warn(`[Characters] GET ${CharacterApi.psdUrl(id)} failed:`, error);
                throw new CharacterApiError(0, NETWORK_MESSAGE);
            }
            if (!res.ok) {
                throw new CharacterApiError(res.status, res.status === 404
                    ? 'this character’s layered image was not found.'
                    : `this character’s layered image could not be read (HTTP ${res.status}).`);
            }
            const fingerprint = Core.createFingerprint();
            if (res.body && typeof res.body.getReader === 'function') {
                const reader = res.body.getReader();
                for (;;) {
                    const { done, value } = await reader.read();
                    if (done) break;
                    fingerprint.update(value);
                }
            } else {
                fingerprint.update(new Uint8Array(await res.arrayBuffer()));
            }
            return fingerprint.digest();
        }

        /** "Remove tuning": delete the stored rig-settings.json of character `id`. */
        async _removeTuning(id) {
            if (this._isBusy(id, 'untune')) return;
            const record = this.records.get(id) || { id };
            this._setBusy(id, 'untune', true);
            let removed = false;
            try {
                await CharacterApi.request('DELETE', characterUrl(id, '/rig-settings'));
                removed = true;
            } catch (error) {
                this.notify(`The tuning could not be removed: ${error.message}`, { kind: 'error' });
            } finally {
                this._setBusy(id, 'untune', false);
            }
            if (!removed) return;
            const current = this.records.get(id);
            if (current) {
                current.files = Object.assign({}, current.files || {}, { rig_settings: null });
                this._replaceRow(current);
            }
            this.notify(`Removed the imported tuning of “${displayName(record)}”.`, { kind: 'info', durationMs: 4000 });
            try {
                this.onTuningRemoved(id);
            } catch (error) {
                console.error('[Characters] onTuningRemoved failed:', error);
            }
        }
    }

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { CharacterApi, CharacterCreator };   // Node tests
    }
    if (typeof window !== 'undefined') {
        window.CharacterApi = CharacterApi;
        window.CharacterCreator = CharacterCreator;
    }
})();
