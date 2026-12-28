import { $, EDITABLE_PROP_SPECS, apiPost, flashActed, showToast, store } from './01-core-state-ui.js';
import { updateTopbarHeading } from './02-theme-data.js';
import { renderInvitePage } from './04-invite.js';
import { syncSkinVisibility } from '../v7/17-skin-setup.js';

  /* =========================================================================
   * 13. Page 4: 服务器配置
   * ========================================================================= */
  export function normalizeProps(props) {
    const p = props || {};
    const out = {};
    EDITABLE_PROP_SPECS.forEach((spec) => {
      const raw = p[spec.key];
      if (spec.type === 'bool') {
        // Minecraft server.properties 缺省为 true 的布尔项（未生成配置文件时不误判为关闭正版验证/关闭 PVP 等）
        const defaultTrue = spec.key === 'online-mode' || spec.key === 'pvp' || spec.key === 'allow-nether';
        out[spec.key] = String(raw ?? (defaultTrue ? 'true' : 'false')) === 'true' ? 'true' : 'false';
      } else {
        out[spec.key] = raw != null ? String(raw) : '';
      }
    });
    return out;
  }

  export function applyPropsToForm(props, port) {
    EDITABLE_PROP_SPECS.forEach((spec) => {
      const el = $(spec.id);
      if (!el) return;
      const val = props[spec.key];
      if (spec.type === 'bool') {
        el.checked = val === 'true';
      } else {
        const sv = val == null ? '' : String(val);
        if (el.tagName === 'SELECT' && sv !== '' && !Array.from(el.options).some((o) => o.value === sv)) {
          el.add(new Option(`${sv}（当前值）`, sv));
        }
        el.value = sv;
      }
    });
    const portEl = $('cfg-server-port');
    if (portEl && port != null) portEl.value = String(port);
  }

  export function readFormProps() {
    const out = {};
    EDITABLE_PROP_SPECS.forEach((spec) => {
      const el = $(spec.id);
      if (!el) return;
      if (spec.type === 'bool') {
        out[spec.key] = el.checked ? 'true' : 'false';
      } else {
        out[spec.key] = String(el.value ?? '').trim();
      }
    });
    return out;
  }

  export function syncConfigFromState(rawProps, port) {
    if (!rawProps) return;
    const normalized = normalizeProps(rawProps);
    const portEl = $('cfg-server-port');
    if (portEl && port != null) portEl.value = String(port);

    // 首次加载或当前无未保存改动时同步远端 props，避免覆盖正在编辑的表单
    if (!store.savedProps || store.configDirtyCount === 0) {
      const prevSig = JSON.stringify(store.savedProps);
      const nextSig = JSON.stringify(normalized);
      if (prevSig !== nextSig) {
        store.savedProps = normalized;
        applyPropsToForm(normalized, port);
        updateConfigDirtyState();
      }
    }
  }

  export function updateConfigDirtyState() {
    if (!store.savedProps) return;
    const current = readFormProps();
    let changed = 0;
    EDITABLE_PROP_SPECS.forEach((spec) => {
      if (current[spec.key] !== store.savedProps[spec.key]) changed += 1;
    });

    store.configDirtyCount = changed;
    const bar = $('config-dirty-bar');
    const navBadge = $('nav-badge-config');
    if (bar) bar.classList.toggle('is-dirty', changed > 0);
    if (navBadge) navBadge.classList.toggle('is-hidden', changed === 0);

    const countEl = $('config-dirty-count');
    if (countEl) {
      countEl.textContent = changed > 0 ? `有 ${changed} 项未保存的配置更改` : '所有配置已保存';
    }
    if (store.view === 'config') updateTopbarHeading();
    try { syncSkinVisibility(); } catch (e) {}
  }

  export function resetConfigForm() {
    if (!store.savedProps) return;
    applyPropsToForm(store.savedProps, store.state?.port || store.state?.props?.['server-port']);
    updateConfigDirtyState();
    showToast('已恢复为上次保存的配置', 'info', 2000);
  }

  export async function saveConfigForm() {
    if (store.busy.configSave || store.configDirtyCount === 0) return;
    const properties = readFormProps();
    const saveBtn = $('btn-config-save');

    store.busy.configSave = true;
    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.classList.add('is-loading');
    }

    try {
      const res = await apiPost('/api/properties', { properties });
      const returnedProps = normalizeProps(res?.props || properties);
      store.savedProps = returnedProps;
      if (store.state) store.state.props = { ...(store.state.props || {}), ...returnedProps };
      applyPropsToForm(returnedProps, store.state?.port);
      updateConfigDirtyState();
      renderInvitePage(true);
      showToast('已保存（重启服务器后生效）', 'ok', 3600);
      flashActed($('config-form'));
    } catch (err) {
      showToast(`保存配置失败：${err.message}`, 'error', 4200);
    } finally {
      store.busy.configSave = false;
      if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.classList.remove('is-loading');
      }
    }
  }
