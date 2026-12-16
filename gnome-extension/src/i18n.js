// SPDX-License-Identifier: GPL-3.0-or-later
// GNOME 扩展及独立设置窗口共用的语言选择和界面文案格式化。

import {messages} from './zhCN.js';

// GJS 按系统语言优先级返回地区、编码和语言变体。无 GNOME 环境的单元测试使用英文。
const language = globalThis.imports?.gi.GLib.get_language_names()[0] ?? 'en';
const chinese = /^zh(?:[_.@-]|$)/i.test(language);

/**
 * 翻译界面文案，支持普通字符串和带变量的标签模板。
 * @param {string|TemplateStringsArray} source 英文原文或模板片段
 * @param {...unknown} values 动态内容，按原样插入，不参与翻译
 * @returns {string} 当前系统语言的文案，缺少译文时返回英文
 */
export function tr(source, ...values) {
    if (typeof source === 'string')
        return chinese && Object.hasOwn(messages, source) ? messages[source] : source;

    if (chinese) {
        const key = source.reduce((text, part, index) => text + '%' + index + part);
        if (Object.hasOwn(messages, key))
            return messages[key].replace(/%(\d+)/g, (_, index) => String(values[index - 1]));
    }
    return source.reduce((text, part, index) => text + values[index - 1] + part);
}
