// SPDX-License-Identifier: GPL-3.0-or-later
// 多会话排序、审批合并和中英文状态文案。

import {tr} from './i18n.js';
import * as Palette from './palette.js';

const STATES = {
    approval: [tr('Approval needed'), Palette.ORANGE],
    question: [tr('Waiting for reply'), Palette.ORANGE],
    working: [tr('Running'), Palette.BLUE],
    failed: [tr('Failed'), Palette.RED],
    stopped: [tr('Stopped'), Palette.WHITE],
    done: [tr('Completed'), Palette.GREEN],
};
const ORDER = Object.keys(STATES);
const ACTIONS = {
    command: [tr('Running command'), tr('Ran command')],
    read: [tr('Reading files'), tr('Read files')],
    search: [tr('Searching files'), tr('Searched files')],
    edit: [tr('Editing files'), tr('Edited files')],
    web: [tr('Searching the web'), tr('Searched the web')],
    image: [tr('Viewing image'), tr('Viewed image')],
    plan: [tr('Updating plan'), tr('Updated plan')],
    tool: [tr('Calling tool'), tr('Called tool')],
};

function actionText(item) {
    if (item.phase === 'thinking')
        return tr('Thinking');
    if (item.phase === 'unchanged')
        return tr('Edit not applied');
    if (item.phase === 'edit' && item.count) {
        if (item.count === 1)
            return item.completed ? tr('Edited 1 file') : tr('Editing 1 file');
        return item.completed ? tr`Edited ${item.count} files` : tr`Editing ${item.count} files`;
    }
    return ACTIONS[item.phase]?.[item.completed ? 1 : 0] ?? STATES.working[0];
}

/**
 * 将本地会话与尚未解决的 D-Bus 审批合并，按待处理、运行中、已结束排序。
 * @param {Array} sessions 本地会话快照
 * @param {Map} pending 请求 ID 到 Codex 会话 ID 的映射
 * @returns {Array} 带图标、颜色和状态文案的会话列表
 */
export function agentRows(sessions, pending) {
    const approvals = new Set(pending.values());
    return sessions.map(item => {
        const codex = item.provider === 'codex';
        const state = codex && approvals.has(item.session) && item.state === 'working' ? 'approval' : item.state;
        const [status, color] = STATES[state];
        const text = codex && state === 'working' ? actionText(item) : status;
        return {...item, state, text, color, name: codex ? 'Codex' : 'Antigravity',
            icon: codex ? 'isle-openai' : 'isle-agy'};
    }).sort((a, b) => ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || b.since - a.since);
}

/** 录屏和共享时只显示应用名与通用动作，审批或提问覆盖运行文案。 */
export function agentCopy(row, sharing) {
    const title = sharing ? '' : row.title || '';
    const name = sharing || !row.project ? row.name : `${row.name} · ${row.project}`;
    const detail = !sharing && row.state === 'working' && row.detail;
    const status = !detail ? row.text : row.phase === 'thinking' ? detail : `${row.text} · ${detail}`;
    return {title, name, status};
}

/** 只有单任务才显示会话文字，多任务同一大类按原有状态计数。 */
export function compactCopy(rows, sharing) {
    const first = rows[0];
    // 进度岛已有完整说明，主岛只保留计时和徽标。待处理事项照常显示。
    if (!sharing && rows.length === 1 && first.provider === 'codex' && first.state === 'working' && first.commentary)
        return {title: '', status: ''};
    if (rows.length === 1)
        return agentCopy(first, sharing);
    const count = rows.filter(row => row.state === first.state).length;
    const status = count > 1 ? `${STATES[first.state][0]} ×${count}` : first.text;
    return {title: '', status};
}

/** 同一毫秒到达时保持顺序，避免工具状态或审批变化使预览跳到另一会话。 */
export function newestProgress(a, b) {
    return b.time - a.time || a.session.localeCompare(b.session);
}

/** 只按公开进度的时间排序。悬停时保留已有行的位置，新会话排在末尾。 */
export function progressRows(rows, sharing, reading = []) {
    if (sharing)
        return [];
    const order = new Map(reading.map((row, index) => [row.session, index]));
    const rank = row => order.get(row.session) ?? order.size;
    const live = rows.filter(row => row.provider === 'codex' && row.commentary &&
        ['working', 'approval', 'question'].includes(row.state));
    const headings = live.map(row => row.title || row.project || 'Codex');
    return live.map((row, i) => {
        const name = headings[i];
        const title = headings.indexOf(name) === headings.lastIndexOf(name) ? name
            : `${name} · ${row.session.slice(-6)}`;
        return {session: row.session, title, text: row.commentary, time: row.commentaryAt || row.since * 1000};
    }).sort((a, b) => rank(a) - rank(b) || newestProgress(a, b));
}

/** 浮窗使用屏幕坐标，避开主岛和顶栏左侧已有的按钮。 */
export function progressFrame({monitor, left, top, body, occupied, scale}) {
    const gap = Math.round(8 * scale);
    const right = Math.round(left) - gap;
    const room = right - monitor.x - gap - Math.ceil(occupied);
    if (room < 72 * scale || body < 18 * scale)
        return null;
    const width = Math.min(room, Math.round(304 * scale));
    const height = Math.min(body, Math.round(28 * scale));
    const y = monitor.y + Math.round(top + (body - height) / 2);
    const panelWidth = Math.min(monitor.width - 2 * gap, Math.round(440 * scale));
    return {
        x: right - width, y, width, height,
        panelX: Math.max(monitor.x + gap, right - panelWidth), panelWidth,
        panelY: y + height + Math.round(4 * scale),
        maxHeight: Math.floor(monitor.height * 0.5),
    };
}

/**
 * 收起时优先提示待处理事项，有活跃任务时不再计入已结束的会话。
 * @param {Array} rows 已排序的会话
 * @returns {Array} 需要在顶栏显示的会话
 */
export function compactAgents(rows) {
    const live = rows.filter(row => ['approval', 'question', 'working'].includes(row.state));
    return live.length ? live : rows;
}
