// SPDX-License-Identifier: GPL-3.0-or-later
// 每个 Shell 只启动一个只读采集器，所有显示器共享同一份会话快照。

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

import {agentRows} from './agentRules.js';

const PROVIDERS = ['codex', 'agy'];

/** 管理本地子进程和审批状态，生命周期跟随 Isle 的桌面会话。 */
export class AgentActivity {
    /**
     * @param {Gio.Settings} settings 扩展的状态显示开关
     * @param {Function} publish 接收排序后会话列表的回调
     */
    constructor(settings, publish) {
        this._settings = settings;
        this._publish = publish;
        this._pending = new Map(); // 每个请求独立撤回，避免并行审批相互覆盖。
        this._sessions = [];
        this._handlers = [...PROVIDERS, 'codex-details'].map(id =>
            settings.connect(`changed::agent-activity-${id}`, () => this._start()));
        this._start();
    }

    /** 记录或移除请求 id 对应的 Codex 会话 session，立即更新可见状态。 */
    approval(id, session) {
        if (session)
            this._pending.set(id, session);
        else if (!this._pending.delete(id))
            return;
        this._publish(agentRows(this._sessions, this._pending));
    }

    /** 守护进程断开时原有审批都已失效。 */
    clearApprovals() {
        this._pending.clear();
        this._publish(agentRows(this._sessions, this._pending));
    }

    _start() {
        this._stop();
        this._sessions = [];
        this._publish([]);
        const providers = PROVIDERS.filter(id => this._settings.get_boolean(`agent-activity-${id}`));
        if (!providers.length)
            return;
        if (providers.includes('codex') && this._settings.get_boolean('agent-activity-codex-details'))
            providers.push('--codex-details');
        const python = GLib.find_program_in_path('python3');
        if (!python) {
            console.warn('Isle: Python 3 is required for agent activity');
            return;
        }
        const script = Gio.File.new_for_uri(import.meta.url).get_parent().get_child('agent_activity.py');
        let child;
        try {
            child = Gio.Subprocess.new([python, '-I', '-B', script.get_path(), ...providers],
                Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE);
        } catch (e) {
            console.warn(`Isle: cannot watch agent activity: ${e.message}`);
            return;
        }
        this._child = child;
        const stream = new Gio.DataInputStream({base_stream: child.get_stdout_pipe()});
        const read = () => stream.read_line_async(GLib.PRIORITY_DEFAULT, null, (_stream, result) => {
            if (this._child !== child)
                return;
            try {
                const [line] = stream.read_line_finish_utf8(result);
                if (line === null)
                    return;
                this._sessions = JSON.parse(line);
                this._publish(agentRows(this._sessions, this._pending));
            } catch (e) {
                console.warn(`Isle: invalid activity snapshot: ${e.message}`);
                child.force_exit();
                return;
            }
            read();
        });
        read();
        child.wait_async(null, () => {
            if (this._child !== child)
                return;
            this._child = null;
            this._sessions = [];
            this._publish([]);
            this._retry = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 30, () => {
                this._retry = 0;
                this._start();
                return GLib.SOURCE_REMOVE;
            });
        });
    }

    _stop() {
        if (this._retry)
            GLib.source_remove(this._retry);
        this._retry = 0;
        // 关闭标准输入同时覆盖正常退出和 Shell 意外终止。
        this._child?.get_stdin_pipe().close(null);
        this._child = null;
    }

    /** 断开设置监听并关闭进程管道，无返回值。 */
    destroy() {
        this._handlers.forEach(id => this._settings.disconnect(id));
        this._stop();
    }
}
