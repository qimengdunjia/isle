// SPDX-License-Identifier: GPL-3.0-or-later
// 验证多应用并发、审批优先级和收起栏过滤。

import assert from 'node:assert/strict';
import {test} from 'node:test';
import {agentRows, compactAgents} from '../../gnome-extension/src/agentRules.js';

const working = {session: 'one', provider: 'codex', state: 'working', since: 3};
const agy = {...working, provider: 'agy', since: 5};

test('同名会话按应用隔离，撤销一个审批不影响其他审批', () => {
    const pending = new Map([['a', 'one'], ['b', 'one']]);
    pending.delete('a');
    const rows = agentRows([agy, working], pending);
    assert.deepEqual(rows.map(r => [r.name, r.state]), [['Codex', 'approval'], ['Antigravity', 'working']]);
    pending.clear();
    assert.equal(agentRows([agy, working], pending)[0].name, 'Antigravity');
    assert.equal(working.state, 'working');
});

test('待回答优先显示，完成项留在通知页，全部结束时显示完成状态', () => {
    const done = {...working, state: 'done'};
    const question = {...working, state: 'question', session: 'two'};
    const rows = agentRows([done, agy, question], new Map());
    assert.deepEqual(compactAgents(rows).map(r => r.state), ['question', 'working']);
    assert.equal(rows.length, 3);
    assert.deepEqual(compactAgents([done]), [done]);
    assert.deepEqual(compactAgents([]), []);
});
