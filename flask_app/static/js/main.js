/* main.js — Flask Question Paper Generator */
'use strict';

// ── Tiny helpers ──────────────────────────────────────────────────────────────
var $ = function(sel, ctx) { return (ctx || document).querySelector(sel); };
var $$ = function(sel, ctx) { return Array.from((ctx || document).querySelectorAll(sel)); };

// ── Alert auto-dismiss (5 s) ──────────────────────────────────────────────────
$$('.alert').forEach(function(el) {
    setTimeout(function() {
        el.style.opacity = '0';
        setTimeout(function() { el.remove(); }, 450);
    }, 5000);
});

// ── Inline alert helper ───────────────────────────────────────────────────────
function showAlert(msg, type) {
    var container = $('.alerts') || $('.content');
    if (!container) return;
    var div = document.createElement('div');
    div.className = 'alert alert-' + (type || 'info');
    div.innerHTML = msg + '<button class="alert-close" onclick="this.parentElement.remove()">×</button>';
    container.prepend(div);
}

// ═══════════════════════════════════════════════════════════════════════════════
//  BLUEPRINT — dynamic section management
// ═══════════════════════════════════════════════════════════════════════════════
var QTYPES = [
    ['MCQ','MCQ'], ['VERY_SHORT_ANSWER','Very Short Answer'],
    ['SHORT_ANSWER','Short Answer'], ['DESCRIPTIVE','Descriptive'],
    ['NUMERICAL','Numerical'], ['PROBLEM_SOLVING','Problem Solving'],
    ['CASE_BASED','Case Based'], ['MIXED','Mixed']
];
var DIFFS  = ['EASY','MEDIUM','HARD','MIXED'];
var BLOOMS = ['REMEMBER','UNDERSTAND','APPLY','ANALYZE','EVALUATE','CREATE','MIXED'];

// Running count of sections currently in the DOM
var _secCount = 0;
var _lastValidSecCount = 1;

function _sectionLabel(idx) {
    // 0→A, 1→B, …, 25→Z, 26→AA, etc.
    var label = '', v = idx + 1;
    while (v > 0) { v--; label = String.fromCharCode(65 + (v % 26)) + label; v = Math.floor(v / 26); }
    return 'Section ' + label;
}

function _makeSelect(name, opts, cur, idx) {
    return '<select name="' + name + '_' + idx + '">' +
        opts.map(function(o) {
            var val = Array.isArray(o) ? o[0] : o;
            var lbl = Array.isArray(o) ? o[1] : (o[0] + o.slice(1).toLowerCase().replace(/_/g,' '));
            return '<option value="' + val + '"' + (val === cur ? ' selected' : '') + '>' + lbl + '</option>';
        }).join('') + '</select>';
}

function _makeSectionHtml(idx, s) {
    s = s || {};
    var reqCount = s.required_question_count || 1;
    var ic  = !!s.internal_choice;
    var pairs = s.choice_pair_count || 0;
    return [
        '<div class="section-row" id="srow_', idx, '">',
          '<div class="section-header">',
            '<span>', _sectionLabel(idx), '</span>',
            '<button type="button" class="section-remove" onclick="removeSection(', idx, ')">✕</button>',
          '</div>',
          '<div class="row-3">',
            '<div class="form-group"><label>Section Name</label>',
              '<input type="text" name="sn_', idx, '" value="', (s.name || _sectionLabel(idx)).replace(/"/g,'&quot;'), '"></div>',
            '<div class="form-group"><label>Required Questions</label>',
              '<input type="number" name="sr_', idx, '" id="req_', idx, '" min="1" max="500" value="', reqCount, '" oninput="syncPairMax(', idx, ')"></div>',
            '<div class="form-group"><label>Marks / Question</label>',
              '<input type="number" name="sm_', idx, '" min="1" max="1000" value="', (s.marks_per_question || 1), '"></div>',
          '</div>',
          '<div class="row-3">',
            '<div class="form-group"><label>Question Type</label>', _makeSelect('st', QTYPES, s.question_type || 'MIXED', idx), '</div>',
            '<div class="form-group"><label>Difficulty</label>', _makeSelect('sd', DIFFS, s.difficulty || 'MIXED', idx), '</div>',
            '<div class="form-group"><label>Bloom Level</label>', _makeSelect('sb', BLOOMS, s.bloom_level || 'MIXED', idx), '</div>',
          '</div>',
          '<div class="row-2">',
            '<div class="form-group">',
              '<label class="inline">',
                '<input type="checkbox" name="sic_', idx, '" id="sic_', idx, '"', (ic ? ' checked' : ''),
                ' onchange="togglePairs(', idx, ')"> Enable Internal Choice (OR pairs)',
              '</label>',
            '</div>',
            '<div class="form-group"><label>OR Pairs</label>',
              '<input type="number" name="sp_', idx, '" id="sp_', idx, '" min="0" max="', reqCount, '" value="', pairs, '"', (ic ? '' : ' disabled'), '>',
            '</div>',
          '</div>',
        '</div>'
    ].join('');
}

function togglePairs(idx) {
    var cb   = $('#sic_' + idx);
    var pair = $('#sp_'  + idx);
    if (!cb || !pair) return;
    pair.disabled = !cb.checked;
    if (!cb.checked) pair.value = 0;
}

function syncPairMax(idx) {
    var req  = $('#req_' + idx);
    var pair = $('#sp_'  + idx);
    if (!req || !pair) return;
    pair.max = req.value;
    if (parseInt(pair.value) > parseInt(req.value)) pair.value = req.value;
}

function reindexSections() {
    var container = $('#sections-container');
    if (!container) return;
    var rows = Array.from(container.querySelectorAll('.section-row'));
    _secCount = rows.length;
    rows.forEach(function(row, idx) {
        row.id = 'srow_' + idx;
        var headerSpan = row.querySelector('.section-header > span');
        if (headerSpan) headerSpan.textContent = _sectionLabel(idx);

        var removeBtn = row.querySelector('.section-remove');
        if (removeBtn) {
            removeBtn.setAttribute('onclick', 'removeSection(' + idx + ')');
        }

        var sn = row.querySelector('input[name^="sn_"]');
        if (sn) sn.name = 'sn_' + idx;

        var sr = row.querySelector('input[name^="sr_"]');
        if (sr) {
            sr.name = 'sr_' + idx;
            sr.id = 'req_' + idx;
            sr.setAttribute('oninput', 'syncPairMax(' + idx + ')');
        }

        var sm = row.querySelector('input[name^="sm_"]');
        if (sm) sm.name = 'sm_' + idx;

        var st = row.querySelector('select[name^="st_"]');
        if (st) st.name = 'st_' + idx;
        var sd = row.querySelector('select[name^="sd_"]');
        if (sd) sd.name = 'sd_' + idx;
        var sb = row.querySelector('select[name^="sb_"]');
        if (sb) sb.name = 'sb_' + idx;

        var sic = row.querySelector('input[name^="sic_"]');
        if (sic) {
            sic.name = 'sic_' + idx;
            sic.id = 'sic_' + idx;
            sic.setAttribute('onchange', 'togglePairs(' + idx + ')');
        }

        var sp = row.querySelector('input[name^="sp_"]');
        if (sp) {
            sp.name = 'sp_' + idx;
            sp.id = 'sp_' + idx;
        }
    });

    _lastValidSecCount = _secCount;
    var el = $('#section-count');
    if (el) el.value = _secCount;
}

function removeSection(idx) {
    var container = $('#sections-container');
    if (!container) return;
    var rows = container.querySelectorAll('.section-row');
    if (rows.length <= 1) {
        showAlert('At least one section is required.', 'warning');
        return;
    }
    var row = $('#srow_' + idx);
    if (row) {
        row.remove();
        reindexSections();
    }
}

function syncToTargetSections(target) {
    var container = $('#sections-container');
    if (!container) return;

    while (_secCount < target) {
        container.insertAdjacentHTML('beforeend', _makeSectionHtml(_secCount, null));
        _secCount++;
    }
    while (_secCount > target) {
        _secCount--;
        var row = $('#srow_' + _secCount);
        if (row) row.remove();
    }
    _lastValidSecCount = _secCount;
    var el = $('#section-count');
    if (el) el.value = _secCount;
}

function applySectionCount() {
    var el = $('#section-count');
    if (!el) return;
    var valStr = (el.value !== undefined ? String(el.value) : '').trim();
    if (valStr === '') {
        el.value = _lastValidSecCount || _secCount || 1;
        return;
    }
    var num = parseInt(valStr, 10);
    if (isNaN(num)) {
        el.value = _lastValidSecCount || _secCount || 1;
        return;
    }
    var clamped = Math.max(1, Math.min(30, num));
    el.value = clamped;
    _lastValidSecCount = clamped;
    syncToTargetSections(clamped);
}

function syncSectionCount() {
    applySectionCount();
}

function onSectionCountBlur() {
    applySectionCount();
}

function onSectionCountChange() {
    applySectionCount();
}

function onSectionCountKeyDown(e) {
    if (e.key === 'Enter') {
        e.preventDefault();
        applySectionCount();
        var el = $('#section-count');
        if (el) el.blur();
    }
}

function stepSectionCount(delta) {
    var el = $('#section-count');
    var cur = parseInt(el ? el.value : _secCount, 10);
    if (isNaN(cur)) cur = _lastValidSecCount || _secCount || 1;
    var target = Math.max(1, Math.min(30, cur + delta));
    if (el) el.value = target;
    _lastValidSecCount = target;
    syncToTargetSections(target);
}

// ── Toggle optional distribution/weight blocks ────────────────────────────────
function toggleOptional(cbId, blockId) {
    var cb  = $('#' + cbId);
    var blk = $('#' + blockId);
    if (cb && blk) blk.style.display = cb.checked ? 'block' : 'none';
}

// ── Collect the full blueprint payload from the form ─────────────────────────
function collectBlueprint() {
    var f = $('#blueprint-form');
    if (!f) return null;

    applySectionCount();

    function fv(n) { var el = f.querySelector('[name="' + n + '"]'); return el ? el.value.trim() : ''; }
    function fn(n) { var el = f.querySelector('[name="' + n + '"]'); return el ? (parseInt(el.value, 10) || 0) : 0; }
    function fc(n) { var el = f.querySelector('[name="' + n + '"]'); return el ? el.checked : false; }

    var sectionRows = Array.from(f.querySelectorAll('.section-row'));
    var sections = sectionRows.map(function(row, i) {
        var ic = row.querySelector('[name^="sic_"]');
        var sn = row.querySelector('[name^="sn_"]');
        var st = row.querySelector('[name^="st_"]');
        var sr = row.querySelector('[name^="sr_"]');
        var sm = row.querySelector('[name^="sm_"]');
        var sd = row.querySelector('[name^="sd_"]');
        var sb = row.querySelector('[name^="sb_"]');
        var sp = row.querySelector('[name^="sp_"]');
        return {
            name: (sn && sn.value.trim()) ? sn.value.trim() : _sectionLabel(i),
            question_type: st ? st.value.trim() : 'MIXED',
            required_question_count: sr ? (parseInt(sr.value, 10) || 1) : 1,
            marks_per_question: sm ? (parseInt(sm.value, 10) || 1) : 1,
            difficulty: sd ? sd.value.trim() : 'MIXED',
            bloom_level: sb ? sb.value.trim() : 'MIXED',
            internal_choice: ic ? ic.checked : false,
            choice_pair_count: (ic && ic.checked && sp) ? (parseInt(sp.value, 10) || 0) : 0,
        };
    });

    var instructions = fv('instructions').split('\n').map(function(l) { return l.trim(); }).filter(Boolean);

    var payload = {
        institution: fv('institution'), exam_name: fv('exam_name'),
        academic_session: fv('academic_session'), subject: fv('subject'),
        course_code: fv('course_code'), semester: fv('semester'),
        exam_date: fv('exam_date'), duration: fv('duration'),
        total_marks: fn('total_marks'),
        instructions: instructions,
        number_of_sections: sections.length,
        number_of_questions: sections.reduce(function(a, s) { return a + s.required_question_count; }, 0),
        sections: sections,
        unit_weightage: {}, topic_weightage: {},
        difficulty_distribution: {}, bloom_distribution: {},
    };

    if (fc('configure_difficulty')) {
        ['EASY','MEDIUM','HARD'].forEach(function(d) {
            var el = f.querySelector('[name="diff_' + d + '"]');
            if (el) payload.difficulty_distribution[d] = parseInt(el.value) || 0;
        });
    }
    if (fc('configure_bloom')) {
        ['REMEMBER','UNDERSTAND','APPLY','ANALYZE','EVALUATE','CREATE'].forEach(function(b) {
            var el = f.querySelector('[name="bloom_' + b + '"]');
            if (el) payload.bloom_distribution[b] = parseInt(el.value) || 0;
        });
    }
    $$('[data-unit]', f).forEach(function(el) {
        if (fc('configure_units')) payload.unit_weightage[el.dataset.unit] = parseInt(el.value) || 0;
    });
    $$('[data-topic]', f).forEach(function(el) {
        if (fc('configure_topics')) payload.topic_weightage[el.dataset.topic] = parseInt(el.value) || 0;
    });

    return payload;
}

// ── Blueprint AJAX validate ───────────────────────────────────────────────────
async function validateBlueprint() {
    var btn = $('#validate-btn');
    var resultEl = $('#blueprint-result');
    if (!btn) return;
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Validating…';

    var blueprint = collectBlueprint();
    try {
        var resp = await fetch('/blueprint/validate', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify({ blueprint: blueprint })
        });
        var data = await resp.json();
        _showBlueprintResult(data);
    } catch (e) {
        showAlert('Network error: ' + e.message, 'error');
    } finally {
        btn.disabled = false;
        btn.textContent = 'Validate Blueprint';
    }
}

function _showBlueprintResult(data) {
    var el = $('#blueprint-result');
    if (!el) return;
    el.style.display = 'block';
    var isValid = data.is_valid;
    var html = '<div class="card">';

    if (isValid) {
        html += '<div class="alert alert-success">✅ Blueprint is valid and ready for generation.</div>';
        var d = data.details || {};
        if (d.section_calculations && d.section_calculations.length) {
            html += '<div style="margin-bottom:.75rem">';
            d.section_calculations.forEach(function(s) {
                html += '<div class="calc-row"><span class="calc-name">' + s.name + '</span>' +
                    '<span class="calc-val">' + s.required_question_count + ' q × ' + s.marks_per_question + ' m = ' + s.required_marks + ' marks' +
                    (s.displayed_question_count > s.required_question_count ? ' (' + s.displayed_question_count + ' displayed)' : '') + '</span></div>';
            });
            html += '</div>';
            html += '<div class="totals-row">Total marks: <strong>' + d.calculated_total_marks + '</strong> &nbsp;·&nbsp; Target: <strong>' + d.target_total_marks + '</strong> &nbsp;·&nbsp; Required Q: <strong>' + d.required_question_count + '</strong> &nbsp;·&nbsp; Displayed Q: <strong>' + d.displayed_question_count + '</strong></div>';
        }
        html += '<div class="btn-group" style="margin-top:1rem"><a href="/review" class="btn btn-primary">➔ Generate &amp; Review Paper</a><a href="/questions" class="btn btn-secondary">Browse Question Bank</a></div>';
    } else {
        html += '<div class="alert alert-error">❌ Blueprint has errors. Fix them and validate again.</div>';
        if (data.errors && data.errors.length) {
            html += '<ul class="error-list">' + data.errors.map(function(e) { return '<li>' + e + '</li>'; }).join('') + '</ul>';
        }
    }
    if (data.warnings && data.warnings.length) {
        html += '<div class="alert alert-warning" style="margin-top:.5rem">⚠ ' + data.warnings.join('; ') + '</div>';
    }
    html += '</div>';
    el.innerHTML = html;
    el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

// ═══════════════════════════════════════════════════════════════════════════════
//  PAPER GENERATION — Chunked AJAX with progress bar, cancel, & retry
// ═══════════════════════════════════════════════════════════════════════════════
var _generationCancelled = false;
var _cancelTimeoutTimer = null;

async function generatePaper() {
    _generationCancelled = false;
    await _runGenerationStep(true);
}

async function resumeGeneration() {
    _generationCancelled = false;
    var status = $('#generate-status');
    if (status) status.innerHTML = '';
    await _runGenerationStep(false, true);
}

async function resetGeneration() {
    var btn = $('#generate-btn');
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner"></span> Resetting…';
    }
    try {
        var resp = await fetch('/generate/reset', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify({})
        });
        if (resp.ok) {
            window.location.reload();
        } else {
            alert('Reset failed');
            if (btn) btn.disabled = false;
        }
    } catch (e) {
        alert('Network error resetting generation: ' + e.message);
        if (btn) btn.disabled = false;
    }
}

var _statusPollTimer = null;

function _formatBatchDetail(batch) {
    if (!batch) return '';
    var parts = [];
    if (batch.section_name) parts.push(batch.section_name);
    var qCount = batch.batch_size || 1;
    var qType = batch.question_type ? batch.question_type.replace(/_/g, ' ') : 'Question';
    parts.push(qCount + ' ' + qType + (qCount > 1 && !qType.endsWith('s') ? 's' : ''));
    if (batch.topics && batch.topics.length) {
        var topStr = batch.topics.filter(Boolean).join(', ');
        if (topStr) parts.push('on ' + topStr);
    }
    return '⚡ ' + parts.join(' · ');
}

function _startStatusPolling() {
    _stopStatusPolling();
    var pollFn = async function() {
        if (_generationCancelled) {
            _stopStatusPolling();
            return;
        }
        try {
            var sResp = await fetch('/generate/status');
            if (!sResp.ok) return;
            var sData = await sResp.json();
            if (sData.current_batch) {
                var pDetail = $('#generate-progress-detail');
                if (pDetail) {
                    pDetail.textContent = _formatBatchDetail(sData.current_batch);
                    pDetail.style.display = 'block';
                }
            }
            if (sData.total > 0 && sData.completed !== undefined) {
                var progressBar = $('#generate-progress-bar');
                var progressText = $('#generate-progress-text');
                var progressLabel = $('#generate-progress-label');
                var pPct = Math.min(100, Math.round((sData.completed / sData.total) * 100));
                if (progressBar) progressBar.style.width = pPct + '%';
                if (progressText) progressText.textContent = pPct + '%';
                if (progressLabel) progressLabel.textContent = 'Generating questions (' + sData.completed + ' of ' + sData.total + ')…';
            }
        } catch (_) {}
    };
    pollFn();
    _statusPollTimer = setInterval(pollFn, 700);
}

function _stopStatusPolling() {
    if (_statusPollTimer) {
        clearInterval(_statusPollTimer);
        _statusPollTimer = null;
    }
}

function _showStoppedState(completed, total) {
    _stopStatusPolling();
    var progressDetail = $('#generate-progress-detail');
    if (progressDetail) {
        progressDetail.style.display = 'none';
        progressDetail.textContent = '';
    }
    if (_cancelTimeoutTimer) {
        clearTimeout(_cancelTimeoutTimer);
        _cancelTimeoutTimer = null;
    }
    _generationCancelled = false;
    var btn = $('#generate-btn');
    var cancelBtn = $('#cancel-generate-btn');
    var status = $('#generate-status');
    var progressContainer = $('#generate-progress-container');
    var progressBar = $('#generate-progress-bar');
    var progressText = $('#generate-progress-text');
    var progressLabel = $('#generate-progress-label');

    if (cancelBtn) {
        cancelBtn.style.display = 'none';
        cancelBtn.disabled = false;
        cancelBtn.textContent = '🛑 Cancel / Stop';
    }

    var comp = (completed !== undefined && completed !== null) ? parseInt(completed, 10) : 0;
    var tot = parseInt(total || 0, 10);
    var pct = tot > 0 ? Math.round((comp / tot) * 100) : 0;

    if (progressContainer) progressContainer.style.display = 'block';
    if (progressBar) progressBar.style.width = pct + '%';
    if (progressText) progressText.textContent = pct + '%';
    if (progressLabel) progressLabel.textContent = 'Stopped (' + comp + ' of ' + tot + ')';

    if (btn) {
        btn.disabled = false;
        btn.textContent = 'Resume Generation';
        btn.onclick = function() { resumeGeneration(); };
    }

    if (status) {
        status.innerHTML = '<div class="alert alert-info" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:0.75rem;margin-top:.75rem">' +
            '<span>Stopped at ' + comp + ' of ' + tot + ' questions.</span>' +
            '<div style="display:flex;gap:0.5rem;flex-wrap:wrap;">' +
            '<button type="button" class="btn btn-sm btn-primary" style="min-height:38px;padding:0.4rem 0.8rem;" onclick="resumeGeneration()">Resume</button>' +
            '<button type="button" class="btn btn-sm btn-secondary" style="min-height:38px;padding:0.4rem 0.8rem;" onclick="resetGeneration()">Start over</button>' +
            '</div>' +
            '</div>';
    }
}

async function cancelGeneration() {
    _generationCancelled = true;
    _stopStatusPolling();
    var cancelBtn = $('#cancel-generate-btn');
    var status = $('#generate-status');
    if (cancelBtn) {
        cancelBtn.disabled = true;
        cancelBtn.textContent = 'Stopping…';
    }

    // If server hasn't confirmed cancelled within 10s, show error + Start over button
    if (_cancelTimeoutTimer) clearTimeout(_cancelTimeoutTimer);
    _cancelTimeoutTimer = setTimeout(function() {
        if (_generationCancelled) {
            if (status) {
                status.innerHTML = '<div class="alert alert-error" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:0.75rem;margin-top:.75rem">' +
                    '<span>Server took too long to stop.</span>' +
                    '<button type="button" class="btn btn-sm btn-secondary" style="min-height:38px;padding:0.4rem 0.8rem;" onclick="resetGeneration()">Start over</button>' +
                    '</div>';
            }
            if (cancelBtn) cancelBtn.style.display = 'none';
            var btn = $('#generate-btn');
            if (btn) {
                btn.disabled = false;
                btn.textContent = 'Resume Generation';
                btn.onclick = function() { resumeGeneration(); };
            }
        }
    }, 10000);

    try {
        var resp = await fetch('/generate/cancel', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify({})
        });
        var data = await resp.json();
        if (resp.ok && data.status === 'cancelled') {
            _showStoppedState(data.completed, data.total);
        }
    } catch (e) {
        console.error('Cancel request error:', e);
    }
}

async function _runGenerationStep(restart, isResume) {
    var btn = $('#generate-btn');
    var cancelBtn = $('#cancel-generate-btn');
    var status = $('#generate-status');
    var progressContainer = $('#generate-progress-container');
    var progressBar = $('#generate-progress-bar');
    var progressLabel = $('#generate-progress-label');
    var progressText = $('#generate-progress-text');
    var progressDetail = $('#generate-progress-detail');

    if (!btn) return;

    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Generating questions…';
    if (cancelBtn) {
        cancelBtn.style.display = 'inline-flex';
        cancelBtn.disabled = false;
        cancelBtn.textContent = '🛑 Cancel / Stop';
    }
    if (progressContainer) progressContainer.style.display = 'block';
    if (progressDetail) {
        progressDetail.textContent = '⚡ Initializing AI question generation…';
        progressDetail.style.display = 'block';
    }

    _startStatusPolling();

    try {
        var resp = await fetch('/generate', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify({ restart: Boolean(restart), resume: Boolean(isResume) })
        });
        var data = await resp.json();

        if (!resp.ok) {
            _stopStatusPolling();
            if (progressDetail) progressDetail.style.display = 'none';
            if (status) status.innerHTML = '<div class="alert alert-error">❌ ' + (data.error || 'Generation failed') + '</div>';
            btn.disabled = false;
            btn.textContent = 'Generate, Validate & Assemble Paper';
            if (cancelBtn) cancelBtn.style.display = 'none';
            return;
        }

        if (data.status === 'cancelled' || _generationCancelled) {
            _stopStatusPolling();
            _showStoppedState(data.completed, data.total);
            return;
        }

        if (data.current_batch && progressDetail) {
            progressDetail.textContent = _formatBatchDetail(data.current_batch);
            progressDetail.style.display = 'block';
        }

        if (data.status === 'in_progress') {
            var pct = data.progress_percent || 0;
            if (progressBar) progressBar.style.width = pct + '%';
            if (progressText) progressText.textContent = pct + '%';
            if (progressLabel) progressLabel.textContent = 'Generating questions (' + data.completed + ' of ' + data.total + ')…';

            if (!_generationCancelled) {
                // Auto-continue fetch loop with next chunk
                _runGenerationStep(false);
            } else {
                _stopStatusPolling();
                _showStoppedState(data.completed, data.total);
            }
            return;
        }

        if (data.status === 'completed' || resp.ok) {
            _stopStatusPolling();
            if (progressDetail) progressDetail.style.display = 'none';
            if (_cancelTimeoutTimer) clearTimeout(_cancelTimeoutTimer);
            if (progressBar) progressBar.style.width = '100%';
            if (progressText) progressText.textContent = '100%';
            if (progressLabel) progressLabel.textContent = 'Generation complete! Loading review…';
            if (cancelBtn) cancelBtn.style.display = 'none';

            if (data.fallback_used && status) {
                var warnMsg = data._warning || data.warning || data.message || 'Local fallback was used for some questions — LLM provider unavailable.';
                status.innerHTML = '<div class="alert alert-warning">⚠️ ' + (warnMsg.replace(/^⚠️\s*/, '')) + '</div>';
                setTimeout(function() { window.location.reload(); }, 1200);
            } else {
                window.location.reload();
            }
        }
    } catch (e) {
        _stopStatusPolling();
        if (progressDetail) progressDetail.style.display = 'none';
        if (_generationCancelled) {
            _showStoppedState(0, 0);
            return;
        }
        if (status) status.innerHTML = '<div class="alert alert-error">Network error: ' + e.message + '</div>';
        btn.disabled = false;
        btn.textContent = 'Generate, Validate & Assemble Paper';
        if (cancelBtn) cancelBtn.style.display = 'none';
    }
}

async function retryBackupQuestions(btn) {
    if (!btn) return;
    var origText = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Retrying with AI…';

    try {
        var resp = await fetch('/generate/retry-fallback', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify({})
        });
        var data = await resp.json();
        if (resp.ok) {
            if (data.succeeded_count > 0) {
                window.location.reload();
            } else {
                alert(data.message || 'Retry complete; backup questions were kept.');
                btn.disabled = false;
                btn.innerHTML = origText;
            }
        } else {
            alert('Retry failed: ' + (data.error || 'Server error'));
            btn.disabled = false;
            btn.innerHTML = origText;
        }
    } catch (e) {
        alert('Network error during retry: ' + e.message);
        btn.disabled = false;
        btn.innerHTML = origText;
    }
}

// Check for in-progress generation on page load to auto-resume
document.addEventListener('DOMContentLoaded', function() {
    var meta = $('#gen-state-meta');
    if (!meta) return;

    var status = meta.getAttribute('data-status');
    var cancelled = meta.getAttribute('data-cancelled') === 'true';
    var completed = parseInt(meta.getAttribute('data-completed') || '0', 10);
    var total = parseInt(meta.getAttribute('data-total') || '0', 10);

    // A reload must NOT auto-resume a cancelled run!
    if (status === 'cancelled' || cancelled) {
        _showStoppedState(completed, total);
        return;
    }

    if (status === 'in_progress' && total > 0 && completed < total) {
        var progressBar = $('#generate-progress-bar');
        var progressContainer = $('#generate-progress-container');
        var progressLabel = $('#generate-progress-label');
        var progressText = $('#generate-progress-text');
        var pct = Math.round((completed / total) * 100);
        if (progressContainer) progressContainer.style.display = 'block';
        if (progressBar) progressBar.style.width = pct + '%';
        if (progressText) progressText.textContent = pct + '%';
        if (progressLabel) progressLabel.textContent = 'Resuming generation (' + completed + ' of ' + total + ')…';
        _runGenerationStep(false);
    }
});

// ═══════════════════════════════════════════════════════════════════════════════
//  QUESTION BANK SEARCH — AJAX
// ═══════════════════════════════════════════════════════════════════════════════
async function searchQuestions() {
    var kw   = ($('#search-keyword') || {}).value || '';
    var unit = ($('#search-unit')    || {}).value || '';
    var subj = ($('#search-subject') || {}).value || '';
    var tbody  = $('#q-tbody');
    var countEl = $('#q-count');
    if (!tbody) return;
    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--text-muted)">Searching…</td></tr>';

    try {
        var resp = await fetch('/questions/search', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                keyword: kw.trim(),
                unit: unit === 'All' ? '' : unit,
                subject: subj === 'All' ? '' : subj
            })
        });
        var data = await resp.json();
        _renderQuestions(data.questions || [], tbody, countEl);
    } catch (e) {
        tbody.innerHTML = '<tr><td colspan="7" style="color:var(--error)">Search failed: ' + e.message + '</td></tr>';
    }
}

function _renderQuestions(qs, tbody, countEl) {
    if (countEl) countEl.textContent = qs.length + ' result' + (qs.length !== 1 ? 's' : '');
    if (!qs.length) {
        tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--text-muted)">No questions found.</td></tr>';
        return;
    }
    tbody.innerHTML = qs.map(function(q) {
        var srcBadge = (q.source === 'user')
            ? '<span class="badge badge-user" style="font-size:.75rem">user</span>'
            : '<span class="badge badge-secondary" style="font-size:.75rem">' + _esc(q.source || 'bank') + '</span>';
        return '<tr>' +
            '<td class="truncate" title="' + _esc(q.question_text || '') + '">' + _esc((q.question_text || '').substring(0, 140)) + (q.question_text && q.question_text.length > 140 ? '…' : '') + '</td>' +
            '<td>' + _esc(q.subject || '—') + '</td>' +
            '<td>' + _esc(q.topic || '—') + '</td>' +
            '<td>' + _esc(q.question_type || '') + '</td>' +
            '<td>' + (q.marks || '') + '</td>' +
            '<td>' + _esc(q.difficulty || '') + '/' + _esc(q.bloom_level || '') + '</td>' +
            '<td>' + srcBadge + '</td>' +
        '</tr>';
    }).join('');
}

function _esc(str) {
    return String(str || '')
        .replace(/&/g,'&amp;')
        .replace(/</g,'&lt;')
        .replace(/>/g,'&gt;')
        .replace(/"/g,'&quot;')
        .replace(/'/g,'&#39;');
}

// ═══════════════════════════════════════════════════════════════════════════════
//  UPLOAD — drag-and-drop enhancement
// ═══════════════════════════════════════════════════════════════════════════════
(function() {
    var area = $('.upload-area');
    var inp  = area && area.querySelector('input[type="file"]');
    if (!area || !inp) return;

    area.addEventListener('click', function(e) {
        if (e.target !== inp) inp.click();
    });
    area.addEventListener('dragover', function(e) { e.preventDefault(); area.classList.add('drag-over'); });
    area.addEventListener('dragleave', function() { area.classList.remove('drag-over'); });
    area.addEventListener('drop', function(e) {
        e.preventDefault(); area.classList.remove('drag-over');
        if (e.dataTransfer.files[0]) {
            // DataTransfer is read-only in some browsers; just show the name
            var lbl = $('#upload-filename');
            if (lbl) lbl.textContent = e.dataTransfer.files[0].name;
            // Assign via DataTransfer if supported
            try { inp.files = e.dataTransfer.files; } catch(_) {}
        }
    });
    inp.addEventListener('change', function() {
        var lbl = $('#upload-filename');
        if (lbl && inp.files[0]) lbl.textContent = inp.files[0].name;
    });
})();

// ═══════════════════════════════════════════════════════════════════════════════
//  DOM READY — initialise blueprint sections
// ═══════════════════════════════════════════════════════════════════════════════
document.addEventListener('DOMContentLoaded', function() {
    var container = $('#sections-container');
    if (!container) return;

    // _initialSections and _defaultSectionCount are set by the blueprint template
    var initial  = (typeof _initialSections    !== 'undefined') ? _initialSections    : [];
    var defCount = (typeof _defaultSectionCount !== 'undefined') ? _defaultSectionCount : 1;
    var countEl  = $('#section-count');

    if (initial.length > 0) {
        initial.forEach(function(s, i) {
            container.insertAdjacentHTML('beforeend', _makeSectionHtml(i, s));
            _secCount++;
        });
    } else {
        var n = defCount;
        for (var i = 0; i < n; i++) {
            container.insertAdjacentHTML('beforeend', _makeSectionHtml(i, null));
            _secCount++;
        }
    }
    _lastValidSecCount = _secCount;
    if (countEl) countEl.value = _secCount;

    var bpForm = $('#blueprint-form');
    if (bpForm) {
        bpForm.addEventListener('submit', function(e) {
            e.preventDefault();
            applySectionCount();
        });
    }

    // Restore optional block visibility
    ['configure_difficulty','configure_bloom','configure_units','configure_topics'].forEach(function(id) {
        var cb  = $('#' + id);
        var blk = $('#block_' + id);
        if (cb && blk) blk.style.display = cb.checked ? 'block' : 'none';
    });
});

// ═══════════════════════════════════════════════════════════════════════════════
//  CSRF & REVIEW PAGE ACTIONS (Save to Bank, Replace Question)
// ═══════════════════════════════════════════════════════════════════════════════
function getCsrfToken() {
    var meta = $('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
}

async function regenerateSingleQuestion(secIdx, qIdx, btn) {
    var qEl = $('#q_' + secIdx + '_' + qIdx);
    if (!qEl) return;

    var origHtml = btn ? btn.innerHTML : '✨ Regenerate';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner"></span> Regenerating…';
    }

    try {
        var resp = await fetch('/review/regenerate-question', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify({
                section_idx: secIdx,
                question_idx: qIdx
            })
        });
        var data = await resp.json();

        if (resp.ok && data.question) {
            var q = data.question;

            // Update DOM data attributes
            qEl.dataset.text = q.question_text || '';
            qEl.dataset.options = JSON.stringify(q.options || []);
            qEl.dataset.answer = q.correct_answer || '';
            qEl.dataset.difficulty = q.difficulty || 'MEDIUM';
            qEl.dataset.bloom = q.bloom_level || 'UNDERSTAND';
            qEl.dataset.source = q.source || 'generated';
            if (q.marks) qEl.dataset.marks = q.marks;
            if (q.topic) qEl.dataset.topic = q.topic;
            if (q.unit) qEl.dataset.unit = q.unit;

            // Update question text DOM
            var textEl = qEl.querySelector('.q-text');
            if (textEl) {
                textEl.textContent = q.question_text || '';
            }

            // Update MCQ options DOM
            var existingOpts = qEl.querySelector('.q-options');
            if (q.options && q.options.length > 0) {
                var optsHtml = q.options.map(function(opt) {
                    return '<li>' + _esc(opt) + '</li>';
                }).join('');
                if (existingOpts) {
                    existingOpts.innerHTML = optsHtml;
                } else {
                    var headerEl = qEl.querySelector('.question-header');
                    if (headerEl) {
                        var ul = document.createElement('ul');
                        ul.className = 'q-options';
                        ul.innerHTML = optsHtml;
                        headerEl.parentNode.insertBefore(ul, headerEl.nextSibling);
                    }
                }
            } else if (existingOpts) {
                existingOpts.remove();
            }

            // Update metadata/marks in footer
            var marksEl = qEl.querySelector('.q-marks');
            if (marksEl) {
                var mText = '<strong>' + (q.marks || 1) + ' mark' + (q.marks != 1 ? 's' : '') + '</strong>';
                if (q.topic) mText += ' · <span style="color:var(--text-muted)">Topic: ' + _esc(q.topic) + '</span>';
                if (q.difficulty) mText += ' · <span style="color:var(--text-muted)">' + _esc(q.difficulty) + '</span>';
                if (q.bloom_level) mText += ' · <span style="color:var(--text-muted)">' + _esc(q.bloom_level) + '</span>';
                marksEl.innerHTML = mText;
            }

            // Visual feedback highlight animation
            qEl.style.transition = 'background-color 0.4s ease, box-shadow 0.4s ease';
            var origBg = qEl.style.backgroundColor;
            qEl.style.backgroundColor = 'rgba(79, 142, 247, 0.18)';
            qEl.style.boxShadow = '0 0 12px rgba(79, 142, 247, 0.35)';
            setTimeout(function() {
                qEl.style.backgroundColor = origBg || '';
                qEl.style.boxShadow = '';
            }, 1400);

            showAlert('✨ ' + (data.message || 'Question regenerated successfully!'), 'success');
        } else {
            showAlert('❌ ' + (data.error || 'Failed to regenerate question.'), 'error');
        }
    } catch (e) {
        showAlert('Network error: ' + e.message, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origHtml;
        }
    }
}

async function saveQuestionToBank(secIdx, qIdx, btn) {
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Saving…';
    }
    try {
        var resp = await fetch('/review/save-to-bank', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify({
                section_idx: secIdx,
                question_idx: qIdx
            })
        });
        var data = await resp.json();
        if (resp.ok) {
            showAlert('✅ ' + (data.message || 'Saved to question bank!'), 'success');
            if (btn) {
                btn.textContent = '✓ Saved';
                btn.classList.remove('btn-secondary');
                btn.classList.add('btn-success');
            }
        } else {
            showAlert('❌ ' + (data.error || 'Failed to save question to bank.'), 'error');
            if (btn) {
                btn.disabled = false;
                btn.textContent = '💾 Save to Bank';
            }
        }
    } catch (e) {
        showAlert('Network error: ' + e.message, 'error');
        if (btn) {
            btn.disabled = false;
            btn.textContent = '💾 Save to Bank';
        }
    }
}

function openReplaceModal(secIdx, qIdx) {
    var qEl = $('#q_' + secIdx + '_' + qIdx);
    if (!qEl) return;

    var sTitle = qEl.dataset.stitle || 'Section';
    var qNum = qEl.dataset.qnum || (qIdx + 1);
    var qType = (qEl.dataset.qtype || 'SHORT_ANSWER').toUpperCase();
    var marks = qEl.dataset.marks || '1';
    var topic = qEl.dataset.topic || '—';
    var text = qEl.dataset.text || '';
    var diff = qEl.dataset.difficulty || 'MEDIUM';
    var bloom = qEl.dataset.bloom || 'UNDERSTAND';

    $('#replace-modal-title').textContent = '✏ Replace Question Q' + qNum;
    $('#modal-lock-section').textContent = sTitle;
    $('#modal-lock-type').textContent = qType;
    $('#modal-lock-marks').textContent = marks + ' mark' + (marks != 1 ? 's' : '');
    $('#modal-lock-topic').textContent = topic;

    $('#modal-sidx').value = secIdx;
    $('#modal-qidx').value = qIdx;
    $('#modal-qtype').value = qType;
    $('#modal-qtext').value = text;
    $('#modal-difficulty').value = diff;
    $('#modal-bloom').value = bloom;
    $('#modal-also-save').checked = false;
    $('#modal-status').innerHTML = '';

    var mcqBox = $('#modal-mcq-options');
    if (qType === 'MCQ') {
        mcqBox.style.display = 'block';
        var opts = [];
        try {
            opts = JSON.parse(qEl.dataset.options || '[]');
        } catch (_) {}
        $('#modal-opt-a').value = (opts[0] || '').replace(/^[A-D][\)\.]\s*/, '');
        $('#modal-opt-b').value = (opts[1] || '').replace(/^[A-D][\)\.]\s*/, '');
        $('#modal-opt-c').value = (opts[2] || '').replace(/^[A-D][\)\.]\s*/, '');
        $('#modal-opt-d').value = (opts[3] || '').replace(/^[A-D][\)\.]\s*/, '');

        var ans = qEl.dataset.answer || '';
        var ansCode = 'A';
        if (ans.startsWith('B') || ans === opts[1]) ansCode = 'B';
        else if (ans.startsWith('C') || ans === opts[2]) ansCode = 'C';
        else if (ans.startsWith('D') || ans === opts[3]) ansCode = 'D';
        $('#modal-correct-ans').value = ansCode;
    } else {
        mcqBox.style.display = 'none';
    }

    var modal = $('#replace-modal');
    if (modal) modal.classList.add('open');
}

function closeReplaceModal() {
    var modal = $('#replace-modal');
    if (modal) modal.classList.remove('open');
}

async function submitReplaceQuestion() {
    var sIdx = parseInt($('#modal-sidx').value);
    var qIdx = parseInt($('#modal-qidx').value);
    var qType = $('#modal-qtype').value;
    var text = ($('#modal-qtext').value || '').trim();
    var diff = $('#modal-difficulty').value;
    var bloom = $('#modal-bloom').value;
    var alsoSave = $('#modal-also-save').checked;
    var statusEl = $('#modal-status');
    var submitBtn = $('#modal-submit-btn');

    if (!text) {
        if (statusEl) statusEl.innerHTML = '<div class="alert alert-error">Question text cannot be empty.</div>';
        return;
    }

    var payload = {
        section_idx: sIdx,
        question_idx: qIdx,
        question_text: text,
        difficulty: diff,
        bloom_level: bloom,
        also_save_to_bank: alsoSave
    };

    if (qType === 'MCQ') {
        var optA = ($('#modal-opt-a').value || '').trim();
        var optB = ($('#modal-opt-b').value || '').trim();
        var optC = ($('#modal-opt-c').value || '').trim();
        var optD = ($('#modal-opt-d').value || '').trim();
        if (!optA || !optB || !optC || !optD) {
            if (statusEl) statusEl.innerHTML = '<div class="alert alert-error">All 4 MCQ options are required.</div>';
            return;
        }
        payload.options = [optA, optB, optC, optD];
        payload.correct_answer = $('#modal-correct-ans').value;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = 'Saving…';
    if (statusEl) statusEl.innerHTML = '';

    try {
        var resp = await fetch('/review/replace-question', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify(payload)
        });
        var data = await resp.json();
        if (resp.ok) {
            closeReplaceModal();
            showAlert('✅ ' + (data.message || 'Question replaced successfully!'), data.warning ? 'warning' : 'success');
            setTimeout(function() { window.location.reload(); }, 900);
        } else {
            if (statusEl) statusEl.innerHTML = '<div class="alert alert-error">❌ ' + _esc(data.error || 'Failed to replace question.') + '</div>';
            submitBtn.disabled = false;
            submitBtn.textContent = 'Save Replacement';
        }
    } catch (e) {
        if (statusEl) statusEl.innerHTML = '<div class="alert alert-error">Network error: ' + _esc(e.message) + '</div>';
        submitBtn.disabled = false;
        submitBtn.textContent = 'Save Replacement';
    }
}

// ═══════════════════════════════════════════════════════════════════════════════
//  SAVED PAPERS ACTIONS
// ═══════════════════════════════════════════════════════════════════════════════
async function savePaperToArchive(btn) {
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Saving…';
    }
    try {
        var resp = await fetch('/review/save-paper', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify({})
        });
        var data = await resp.json();
        if (resp.ok) {
            showAlert('✅ ' + (data.message || 'Paper successfully saved!'), 'success');
            if (btn) {
                btn.textContent = '✓ Saved to Archive';
                btn.classList.remove('btn-secondary');
                btn.classList.add('btn-success');
            }
        } else {
            showAlert('❌ ' + (data.error || 'Failed to save paper.'), 'error');
            if (btn) {
                btn.disabled = false;
                btn.textContent = '💾 Save Paper';
            }
        }
    } catch (e) {
        showAlert('Network error: ' + e.message, 'error');
        if (btn) {
            btn.disabled = false;
            btn.textContent = '💾 Save Paper';
        }
    }
}

async function deleteSavedPaper(paperId, btn) {
    if (!confirm('Are you sure you want to delete this saved paper? This cannot be undone.')) {
        return;
    }
    if (btn) btn.disabled = true;
    try {
        var resp = await fetch('/saved-papers/' + paperId + '/delete', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify({})
        });
        var data = await resp.json();
        if (resp.ok) {
            showAlert('✅ ' + (data.message || 'Paper deleted.'), 'success');
            setTimeout(function() { window.location.reload(); }, 600);
        } else {
            showAlert('❌ ' + (data.error || 'Failed to delete paper.'), 'error');
            if (btn) btn.disabled = false;
        }
    } catch (e) {
        showAlert('Network error: ' + e.message, 'error');
        if (btn) btn.disabled = false;
    }
}

async function loadSavedPaperIntoSession(paperId, btn) {
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Opening…';
    }
    try {
        var resp = await fetch('/saved-papers/' + paperId + '/load', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken()
            },
            body: JSON.stringify({})
        });
        var data = await resp.json();
        if (resp.ok && data.redirect) {
            window.location.href = data.redirect;
        } else {
            showAlert('❌ ' + (data.error || 'Failed to open paper.'), 'error');
            if (btn) {
                btn.disabled = false;
                btn.textContent = '📋 Open in Review';
            }
        }
    } catch (e) {
        showAlert('Network error: ' + e.message, 'error');
        if (btn) {
            btn.disabled = false;
            btn.textContent = '📋 Open in Review';
        }
    }
}


