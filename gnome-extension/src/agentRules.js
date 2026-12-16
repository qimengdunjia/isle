// SPDX-License-Identifier: GPL-3.0-or-later
// 多会话排序、审批合并和中英文状态文案。只处理状态，不读取聊天内容。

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
        const [text, color] = STATES[state];
        return {...item, state, text, color, name: codex ? 'Codex' : 'Antigravity',
            icon: codex ? 'isle-openai' : 'isle-agy'};
    }).sort((a, b) => ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || b.since - a.since);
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
