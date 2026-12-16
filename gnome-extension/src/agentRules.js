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
    if (rows.length === 1)
        return agentCopy(first, sharing);
    const count = rows.filter(row => row.state === first.state).length;
    const status = count > 1 ? `${STATES[first.state][0]} ×${count}` : first.text;
    return {title: '', status};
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
