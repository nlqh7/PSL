import { $, S, curInst, instList, toast } from './01-core-state.js';

  /* ---------------- 实例弹层 ---------------- */
  export function openInstanceModal(mode, editId, opener) {
    const dlg = $('#v7-inst-dialog');
    if (!dlg) return;
    let inst = {};
    if (mode === 'edit') {
      const list = instList();
      inst = list.find((x) => x.id === (editId || (curInst() && curInst().id))) || curInst() || {};
      if (!inst.id) { toast('找不到要编辑的实例', 'error'); return; }
    }
    S.modalOpener = opener || document.activeElement;
    const isEdit = mode === 'edit';
    dlg.dataset.mode = mode;
    dlg.dataset.editId = isEdit ? inst.id : '';
    $('#v7-dlg-title').textContent = isEdit ? '实例设置' : '添加实例';
    $('#v7-dlg-sub').textContent = '';
    const f = (id) => $(id);
    f('#v7-f-name').value = inst.name || '';
    f('#v7-f-dir').value = inst.dir || '';
    f('#v7-f-cmods').value = inst.client_mods_dir || '';
    f('#v7-f-pack').value = inst.pack || '';
    f('#v7-f-mc').value = inst.mc || '';
    f('#v7-f-loader').value = inst.loader || '';
    f('#v7-f-memmode').value = inst.mem_mode === 'auto' ? 'auto' : 'manual';
    f('#v7-f-memgb').value = inst.mem_gb || 8;
    f('#v7-f-biv').value = inst.backup_interval_min || 0;
    f('#v7-f-bkeep').value = inst.backup_keep || 10;
    f('#v7-f-pre').value = inst.pre_start || '';
    f('#v7-f-post').value = inst.post_stop || '';
    f('#v7-form-error').textContent = '';
    f('#v7-form-error').hidden = true;
    $('#v7-f-memgb').closest('.v7-field').style.opacity = f('#v7-f-memmode').value === 'auto' ? '.55' : '';
    const saveBtn = $('#v7-form-save span');
    if (saveBtn) saveBtn.textContent = isEdit ? '保存' : '添加';
    try { dlg.showModal(); } catch (e) { dlg.setAttribute('open', ''); }
    requestAnimationFrame(() => { try { f('#v7-f-name').focus(); } catch (e) {} });
    setTimeout(() => { try { if (!dlg.contains(document.activeElement) || document.activeElement === dlg) f('#v7-f-name').focus(); } catch (e) {} }, 60);
  }
  export function closeInstanceModal() {
    const dlg = $('#v7-inst-dialog');
    if (dlg && dlg.open) dlg.close();
  }
  export function formError(msg, field) {
    const el = $('#v7-form-error');
    if (el) { el.textContent = msg; el.hidden = !msg; }
    if (field) { try { field.focus(); } catch (e) {} }
  }
