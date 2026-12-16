// SPDX-License-Identifier: GPL-3.0-or-later
// 验证多应用并发、审批优先级和收起栏过滤。

import assert from 'node:assert/strict';
import {test} from 'node:test';
import {agentCopy, agentRows, compactAgents, compactCopy} from '../../gnome-extension/src/agentRules.js';

const working = {session: 'one', provider: 'codex', state: 'working', since: 3};
const agy = {...working, provider: 'agy', since: 5};

test('Codex 的动作在同一轮内更新，审批、提问和结束状态优先', () => {
    const status = item => agentRows([{...working, ...item}], new Map())[0].text;
    assert.equal(status({phase: 'thinking'}), 'Thinking');
    assert.equal(status({phase: 'command'}), 'Running command');
    assert.equal(status({phase: 'command', completed: true}), 'Ran command');
    assert.equal(status({phase: 'edit', count: 1}), 'Editing 1 file');
    assert.equal(status({phase: 'edit', count: 3, completed: true}), 'Edited 3 files');
    assert.equal(status({phase: 'command', state: 'done'}), 'Completed');
    assert.equal(status({phase: 'web', state: 'question'}), 'Waiting for reply');
    const item = {...working, phase: 'tool', detail: 'lookup'};
    const rows = agentRows([item], new Map([['a', 'one']]));
    assert.equal(compactCopy(rows, false).status, 'Approval needed');
    assert.equal(compactCopy(agentRows([item], new Map()), false).status, 'Calling tool · lookup');
});

test('共享和录屏隐藏标题、项目和搜索词，多会话不共用动作名', () => {
    const item = {...working, title: 'Chat', project: 'isle', phase: 'web', completed: true, detail: 'query'};
    const rows = agentRows([item], new Map());
    assert.deepEqual(compactCopy(rows, false),
        {title: 'Chat', name: 'Codex · isle', status: 'Searched the web · query'});
    const safe = {title: '', name: 'Codex', status: 'Searched the web'};
    assert.deepEqual(compactCopy(rows, true), safe);
    assert.deepEqual(agentCopy(rows[0], true), safe);
    assert.deepEqual(compactCopy(agentRows([item, agy], new Map()), false), {title: '', status: 'Running ×2'});
});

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
