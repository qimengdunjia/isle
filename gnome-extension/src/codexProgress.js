// SPDX-License-Identifier: GPL-3.0-or-later
// 收起的主岛左侧显示最近的进度。两个独立的 chrome 区域不改变主岛的中心和鼠标热区。

import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import Pango from 'gi://Pango';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {newestProgress, progressFrame, progressRows} from './agentRules.js';
import {VERTICAL, iconSize, uiScale} from './compat.js';
import {icon, label} from './widgets.js';

/** 一个显示器一份。指针从预览移到正文时允许短暂离开，长文留在同一个滚动区。 */
export class CodexProgress {
    constructor(island, onHover) {
        this._island = island;
        this._onHover = onHover;
        this._rows = [];
        this._pill = new St.BoxLayout({style_class: 'isle-progress', reactive: true, track_hover: true, visible: false});
        this._pill.add_child(new St.Icon({gicon: icon('isle-openai'), icon_size: iconSize(15),
            accessible_name: 'Codex', y_align: Clutter.ActorAlign.CENTER}));
        this._preview = label('', 'isle-progress-preview', {x_expand: true});
        this._preview.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        this._count = label('', 'isle-progress-count');
        this._pill.add_child(this._preview);
        this._pill.add_child(this._count);
        this._panel = new St.ScrollView({
            style_class: 'isle-progress-panel', visible: false, reactive: true, track_hover: true,
            hscrollbar_policy: St.PolicyType.NEVER, vscrollbar_policy: St.PolicyType.EXTERNAL,
        });
        this._list = new St.BoxLayout({...VERTICAL, style_class: 'isle-progress-list'});
        this._panel.set_child(this._list);
        for (const actor of [this._pill, this._panel]) {
            Main.layoutManager.addChrome(actor);
            actor.connect('notify::hover', () => this._hoverChanged());
        }
        island.connect('geometry-changed', () => this.sync());
        island.connect('notify::mapped', () => this.sync());
        island.connect('destroy', () => {
            this._destroyed = true;
            this._cancel();
            this._panel.destroy();
            this._pill.destroy();
        });
    }

    get hovered() {
        return this._panel.visible || (this._pill.visible && this._pill.hover);
    }

    set hidden(hidden) {
        if (this._hidden !== hidden) {
            this._hidden = hidden;
            this.sync();
        }
    }

    /** 非收起视图传 null，避免悬停预览触发主岛的展开或盖住提醒。 */
    place(monitor, top, body, inBar) {
        this._monitor = monitor;
        this._top = top;
        this._body = body;
        this._inBar = inBar;
        this.sync();
    }

    update(sessions, sharing) {
        const rows = progressRows(sessions, sharing, this._panel.visible ? this._rows : []);
        if (rows.length === this._rows.length && rows.every((row, i) => {
            const old = this._rows[i];
            return row.session === old.session && row.text === old.text && row.title === old.title && row.time === old.time;
        }))
            return;
        this._rows = rows;
        this._showPreview();
        if (this._panel.visible && rows.length)
            this._fill();
        this.sync();
    }

    _showPreview() {
        const rows = this._rows;
        this._preview.text = rows[0]?.text.replace(/\s+/g, ' ') ?? '';
        this._count.visible = rows.length > 1;
        this._count.text = rows.length > 1 ? `+${rows.length - 1}` : '';
    }

    sync() {
        if (this._destroyed || (!this._rows.length && !this._pill.visible))
            return;
        const monitor = this._monitor;
        if (!monitor || !this._rows.length || this._hidden || !this._island.mapped) {
            this._hide();
            return;
        }
        const box = Main.panel._leftBox;
        const occupied = this._inBar && box.visible ? box.get_preferred_width(-1)[1] : 0;
        const frame = progressFrame({monitor, left: this._island.x, top: this._top,
            body: this._body, occupied, scale: uiScale()});
        if (!frame) {
            this._hide();
            return;
        }
        this._frame = frame;
        this._pill.set_position(frame.x, frame.y);
        this._pill.set_size(frame.width, frame.height);
        this._pill.show();
        if (this._panel.visible)
            this._placePanel();
    }

    _hoverChanged() {
        if (this._destroyed || !this._pill.visible)
            return;
        this._cancel();
        if (this._pill.hover || this._panel.hover) {
            if (!this._panel.visible) {
                this._fill();
                this._placePanel();
                this._panel.vadjustment.value = 0;
                this._panel.show();
                this._onHover();
            }
        } else {
            this._leave = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 160, () => {
                this._leave = 0;
                this._close();
                return GLib.SOURCE_REMOVE;
            });
        }
    }

    _fill() {
        this._list.destroy_all_children();
        for (const row of this._rows) {
            const group = new St.BoxLayout({...VERTICAL, style_class: 'isle-progress-group'});
            const title = new St.Label({text: row.title, style_class: 'isle-progress-title'});
            // 同名会话的末尾有短标识，标题过长时仍能区分。
            title.clutter_text.ellipsize = Pango.EllipsizeMode.MIDDLE;
            const message = new St.Label({text: row.text, style_class: 'isle-progress-message'});
            message.clutter_text.set({single_line_mode: false, line_wrap: true,
                line_wrap_mode: Pango.WrapMode.WORD_CHAR, ellipsize: Pango.EllipsizeMode.NONE});
            group.add_child(title);
            group.add_child(message);
            this._list.add_child(group);
        }
    }

    _placePanel() {
        const {panelX, panelY, panelWidth, maxHeight} = this._frame;
        const height = this._list.get_preferred_height(panelWidth)[1];
        this._panel.set_position(panelX, panelY);
        this._panel.set_size(panelWidth, Math.min(maxHeight, Math.ceil(height)));
    }

    _cancel() {
        if (this._leave)
            GLib.source_remove(this._leave);
        this._leave = 0;
    }

    _hide() {
        this._cancel();
        this._pill.hide();
        this._close();
    }

    _close() {
        if (!this._panel.visible)
            return;
        this._panel.hide();
        this._list.destroy_all_children();
        // 恢复到最近发出进度的会话，不让其它会话的工具调用抢占预览。
        this._rows.sort(newestProgress);
        this._showPreview();
        this._onHover();
    }
}
