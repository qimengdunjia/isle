// SPDX-License-Identifier: GPL-3.0-or-later
// 验证 GNOME 系统语言选择、英文回退和动态参数安全插入。

import GLib from 'gi://GLib';
import {tr} from '../../gnome-extension/src/i18n.js';
import {messages} from '../../gnome-extension/src/zhCN.js';
import {describeActions} from '../../gnome-extension/src/actionRules.js';

// 变量包含翻译键、占位符及替换语法时仍需逐字保留。
const app = 'Home %2 $&';
const chinese = GLib.get_language_names()[0].startsWith('zh');
for (const [actual, expected] of [
    [tr('Settings'), chinese ? '设置' : 'Settings'],
    [tr('unknown'), 'unknown'],
    [tr`Unknown ${app}`, 'Unknown ' + app],
    [describeActions([{type: 'open_app', app}]), chinese ? `正在打开${app}…` : `Opening ${app}…`],
    [describeActions([{type: 'bluetooth', on: false}]), chinese ? '正在关闭蓝牙…' : 'Turning Bluetooth off…'],
]) {
    if (actual !== expected)
        throw new Error(`${actual} != ${expected}`);
}

// 所有译文必须完整保留动态变量，允许根据中文语序调整位置。
const slots = text => (text.match(/%\d+/g) ?? []).sort().join(',');
for (const [key, value] of Object.entries(messages)) {
    if (!value || slots(key) !== slots(value))
        throw new Error(key);
}
print(`i18n: ${Object.keys(messages).length} messages passed`);
