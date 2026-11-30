const $ = (id) => document.getElementById(id);
const token = document.querySelector('meta[name="app-token"]').content;
const types = { '': '全部素材', image: '图片', video: '视频', audio: '音频' };
const glyphs = { image: '▧', video: '▷', audio: '♫' };
const pageSize = 60;
let preferences = {};
let kind = '';
let offset = 0;
let selected = null;
let listVersion = 0;
let rendered = '';
let searchTimer;
let noticeTimer;
let importing = false;
let importPlan = null;
let importVersion = 0;
let previewTimer;
let historyOffset = 0;
let historyPageSize = 40;
let historyVersion = 0;
let stopped = false;

async function api(path, data) {
  const options = { headers: { 'X-App-Token': token } };
  if (data !== undefined) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '操作失败，请重试。');
  return result;
}

function message(text, error = false) {
  const notice = $('notice');
  const dialog = document.querySelector('dialog[open]');
  (dialog || document.body).append(notice);
  notice.textContent = text;
  notice.classList.toggle('error', error);
  notice.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice.hidden = true; }, error ? 6500 : 3600);
}

function showError(error) {
  message(error instanceof TypeError ? '暂时无法连接本地服务，请重新启动应用。' : error.message, true);
}

function label(text, className) {
  const element = document.createElement('span');
  element.textContent = text;
  element.className = className;
  return element;
}

function filename(path) {
  return path.split(/[/\\]/).at(-1);
}

function mediaUrl(item) {
  return `/media/${token}/${item.id}?v=${item.updated}`;
}

function setPreferences(value) {
  preferences = value;
  const hasRoot = Boolean(value.root) && !stopped;
  $('root-name').textContent = hasRoot ? filename(value.root) || value.root : '添加目录';
  $('root-path').textContent = value.root || '';
  $('root-button').title = value.root || '添加素材库目录';
  $('scan-button').disabled = !hasRoot;
  $('search').disabled = !hasRoot;
  $('import-button').disabled = !hasRoot;
  $('watch-button').disabled = !hasRoot;
  $('history-button').disabled = !hasRoot;
  $('watch-indicator').classList.toggle('active', Boolean(value.watch));
  $('watch-label').textContent = value.watch ? '收件箱监看中' : '收件箱监看';
  $('watch-button').title = value.error || '';
}

function clearInspector() {
  selected = null;
  $('preview').replaceChildren();
  $('inspector').hidden = true;
  $('workspace').classList.remove('detail');
  document.querySelector('.card[aria-pressed="true"]')?.setAttribute('aria-pressed', 'false');
}

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  const unit = Math.min(3, Math.floor(Math.log(bytes) / Math.log(1024)));
  return `${(bytes / 1024 ** unit).toFixed(1)} ${['B', 'KB', 'MB', 'GB'][unit]}`;
}

function openInspector(item) {
  document.querySelector('.card[aria-pressed="true"]')?.setAttribute('aria-pressed', 'false');
  document.querySelector(`[data-asset="${item.id}"]`)?.setAttribute('aria-pressed', 'true');
  selected = item;
  $('inspector').hidden = false;
  $('workspace').classList.add('detail');
  $('asset-name').textContent = filename(item.path);
  $('tags').value = item.tags;
  $('note').value = item.note;
  const metadata = [['位置', item.path], ['大小', formatSize(item.bytes)],
    ['修改时间', new Date(item.updated / 1e6).toLocaleString('zh-CN')]];
  if (item.original) metadata.unshift(['原文件名', item.original]);
  const details = $('asset-meta');
  details.replaceChildren();
  for (const [term, value] of metadata) {
    const dt = document.createElement('dt');
    const dd = document.createElement('dd');
    dt.textContent = term;
    dd.textContent = value;
    details.append(dt, dd);
  }
  const preview = $('preview');
  preview.textContent = '此格式可以搜索，请用本机软件打开预览。';
  if (item.preview) {
    const media = document.createElement(item.kind === 'image' ? 'img' : item.kind);
    if (item.kind === 'image') {
      media.alt = filename(item.path);
    } else {
      media.controls = true;
      media.preload = 'metadata';
    }
    media.addEventListener('error', () => {
      if (preview.contains(media)) preview.textContent = '浏览器无法预览这个文件，可以复制路径在本机打开。';
    });
    media.src = mediaUrl(item);
    preview.replaceChildren(media);
  }
}

function card(item) {
  const button = document.createElement('button');
  button.className = 'card';
  button.type = 'button';
  button.dataset.asset = item.id;
  button.title = item.path;
  button.setAttribute('aria-pressed', String(item.id === selected?.id));
  const thumb = label(glyphs[item.kind], 'thumb');
  thumb.dataset.kind = item.kind;
  thumb.setAttribute('aria-hidden', 'true');
  if (item.kind === 'image' && item.preview) {
    const image = document.createElement('img');
    image.alt = '';
    image.loading = 'lazy';
    image.addEventListener('error', () => image.remove());
    image.src = mediaUrl(item);
    thumb.append(image);
  }
  const info = label('', 'card-content');
  const name = document.createElement('strong');
  name.className = 'file-name';
  name.textContent = filename(item.path);
  const folder = item.path.includes('/') ? item.path.substring(0, item.path.lastIndexOf('/')) : types[item.kind];
  info.append(name, label(item.tags || folder, 'file-subtitle'));
  button.append(thumb, info);
  button.addEventListener('click', () => openInspector(item));
  return button;
}

function emptyAction() {
  if (!preferences.root) $('root-button').click();
  else if ($('search').value || kind) {
    $('search').value = '';
    document.querySelector('[data-kind=""]').click();
  } else $('import-button').click();
}

async function refresh({ keepSelection = true } = {}) {
  const version = ++listVersion;
  const query = $('search').value.trim();
  const values = new URLSearchParams({ kind, q: query, offset });
  const result = preferences.root ? await api(`/api/assets?${values}`) : { total: 0, items: [] };
  if (version !== listVersion) return;
  if (offset && !result.items.length) {
    offset = Math.max(0, Math.floor((result.total - 1) / pageSize) * pageSize);
    return refresh({ keepSelection });
  }
  $('view-title').textContent = types[kind];
  $('asset-count').textContent = preferences.root ? `${result.total.toLocaleString('zh-CN')} 项素材` : '选择一个文件夹开始';
  $('pagination').hidden = result.total <= pageSize;
  $('previous').disabled = offset === 0;
  $('next').disabled = offset + pageSize >= result.total;
  $('page-label').textContent = `${Math.floor(offset / pageSize) + 1} / ${Math.ceil(result.total / pageSize)}`;
  $('empty').hidden = result.items.length > 0;
  if (!preferences.root) {
    $('empty-title').textContent = '添加你的素材库';
    $('empty-details').textContent = '在一个地方搜索图片、视频和音频。';
    $('empty-action').textContent = '添加目录';
  } else if (query || kind) {
    $('empty-title').textContent = '没有找到匹配素材';
    $('empty-details').textContent = '试试素材的原文件名，或清除筛选。';
    $('empty-action').textContent = '清除筛选';
  } else {
    $('empty-title').textContent = '这个素材库还是空的';
    $('empty-details').textContent = '导入素材，或者把已有素材放入目录后刷新索引。';
    $('empty-action').textContent = '导入并命名';
  }
  const currentItem = result.items.find((item) => item.id === selected?.id);
  if (!keepSelection || !currentItem) clearInspector();
  else if (currentItem.path !== selected.path) openInspector(currentItem);
  const signature = JSON.stringify(result.items);
  if (signature !== rendered) {
    $('grid').replaceChildren(...result.items.map(card));
    rendered = signature;
  }
}

function watchDialog() {
  $('inbox-path').textContent = preferences.inbox;
  $('watch-toggle').checked = preferences.watch;
  $('watch-prefix').value = preferences.prefix || '';
  updateExamples();
  $('watch-dialog').showModal();
}

function updateExamples() {
  const now = new Date();
  const part = (value) => String(value).padStart(2, '0');
  const stamp = `${now.getFullYear()}${part(now.getMonth() + 1)}${part(now.getDate())}_${part(now.getHours())}${part(now.getMinutes())}${part(now.getSeconds())}`;
  const normalize = (value) => value.replace(/[<>:"/\\|?*\u0000-\u001f]/g, '-').replace(/\s+/g, ' ').replace(/^[ .-]+|[ .-]+$/g, '');
  const sample = (value) => `${normalize(value) || '图片'}_${stamp}.png`;
  $('watch-example').textContent = sample($('watch-prefix').value);
}

function queueImportPreview() {
  const version = ++importVersion;
  clearTimeout(previewTimer);
  importPlan = null;
  $('apply-import').disabled = true;
  $('apply-import').textContent = '导入';
  $('preview-names').replaceChildren();
  const files = [...$('import-files').files];
  $('import-preview').hidden = files.length === 0;
  if (!files.length) return;
  $('preview-summary').textContent = '正在生成命名预览…';
  previewTimer = setTimeout(async () => {
    try {
      const plan = await api('/api/import/preview', {
        files: files.map(({ name, size }) => ({ name, size })), prefix: $('import-prefix').value,
      });
      if (version !== importVersion || !$('import-dialog').open) return;
      const rows = plan.items.map((item) => {
        const row = document.createElement('li');
        row.append(label(item.original, 'old-name'), label(item.target || item.error, item.target ? 'new-name' : 'invalid-name'));
        return row;
      });
      $('preview-names').replaceChildren(...rows);
      if (plan.items.length === files.length && plan.items.every((item) => item.target)) {
        importPlan = plan;
        $('apply-import').disabled = false;
        $('apply-import').textContent = `导入 ${files.length} 项`;
        $('preview-summary').textContent = '原文件名 → 导入后的文件名';
      } else {
        $('preview-summary').textContent = '请重新选择可导入的文件。';
      }
    } catch (error) {
      if (version === importVersion) $('preview-summary').textContent = error.message;
    }
  }, 170);
}

function upload(file, prefix, target, root, progress) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', `/api/import?${new URLSearchParams({ name: file.name, prefix, target, root })}`);
    request.setRequestHeader('X-App-Token', token);
    request.upload.addEventListener('progress', (event) => { if (event.lengthComputable) progress(event.loaded); });
    request.addEventListener('error', () => reject(new Error('连接中断，文件未导入。')));
    request.addEventListener('load', () => {
      try {
        const result = JSON.parse(request.responseText);
        if (request.status !== 201) throw new Error(result.error || '导入失败。');
        resolve(result);
      } catch (error) { reject(error); }
    });
    request.send(file);
  });
}

async function renderHistory() {
  const version = ++historyVersion;
  const result = await api(`/api/history?offset=${historyOffset}`);
  if (version !== historyVersion) return;
  if (historyOffset && !result.items.length) {
    historyOffset = Math.max(0, Math.floor((result.total - 1) / result.limit) * result.limit);
    return renderHistory();
  }
  historyPageSize = result.limit;
  $('history-summary').textContent = result.total ? `${result.total} 条记录` : '这个素材库还没有命名记录。';
  $('history-pages').hidden = result.total <= result.limit;
  $('history-previous').disabled = historyOffset === 0;
  $('history-next').disabled = historyOffset + historyPageSize >= result.total;
  $('history-page').textContent = `${Math.floor(historyOffset / historyPageSize) + 1} / ${Math.ceil(result.total / historyPageSize)}`;
  const rows = result.items.map((item) => {
    const row = document.createElement('li');
    row.dataset.history = item.id;
    const date = new Date(item.created.replace(' ', 'T') + 'Z').toLocaleString('zh-CN');
    const operation = item.mode === 'import' ? '导入副本' : item.undone ? '已恢复原名' : '监看改名';
    row.append(label(item.original, 'old-name'), label(filename(item.destination), 'new-name'), label(`${operation} · ${date}`, 'history-meta'));
    if (item.mode === 'watch' && !item.undone) {
      const undo = document.createElement('button');
      undo.type = 'button';
      undo.className = 'button secondary';
      undo.textContent = '恢复原名';
      undo.addEventListener('click', async () => {
        undo.disabled = true;
        try {
          const result = await api(`/api/history/${item.id}/undo`, {});
          await Promise.all([renderHistory(), refresh()]);
          message(`已恢复为 ${filename(result.restored)}。`);
        } catch (error) { showError(error); }
        finally { undo.disabled = false; }
      });
      row.append(undo);
    }
    return row;
  });
  $('history-entries').replaceChildren(...rows);
}

function onSubmit(id, callback) {
  $(id).addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = event.submitter;
    button.disabled = true;
    try { await callback(); }
    catch (error) { showError(error); }
    finally { button.disabled = id === 'import-form' && !importPlan; }
  });
}

document.querySelectorAll('[data-close]').forEach((button) => {
  button.addEventListener('click', () => button.closest('dialog').close());
});
$('empty-action').addEventListener('click', emptyAction);
$('close-inspector').addEventListener('click', clearInspector);
$('root-button').addEventListener('click', () => {
  $('root-input').value = preferences.root || '';
  $('root-dialog').showModal();
});
$('watch-button').addEventListener('click', watchDialog);
$('history-button').addEventListener('click', () => {
  historyOffset = 0;
  $('history-dialog').showModal();
  renderHistory().catch(showError);
});
$('history-refresh').addEventListener('click', () => renderHistory().catch(showError));
$('history-previous').addEventListener('click', () => { historyOffset -= historyPageSize; renderHistory().catch(showError); });
$('history-next').addEventListener('click', () => { historyOffset += historyPageSize; renderHistory().catch(showError); });
$('import-button').addEventListener('click', () => {
  $('import-form').reset();
  $('import-progress').hidden = true;
  $('import-status').hidden = true;
  $('import-dialog').showModal();
  queueImportPreview();
});
$('import-files').addEventListener('change', queueImportPreview);
$('import-prefix').addEventListener('input', queueImportPreview);
$('watch-prefix').addEventListener('input', updateExamples);
$('import-dialog').addEventListener('cancel', (event) => { if (importing) event.preventDefault(); });

for (const button of document.querySelectorAll('.filters [data-kind]')) {
  button.addEventListener('click', () => {
    document.querySelector('.filters [aria-pressed="true"]').setAttribute('aria-pressed', 'false');
    button.setAttribute('aria-pressed', 'true');
    kind = button.dataset.kind;
    offset = 0;
    refresh().catch(showError);
  });
}
$('search').addEventListener('input', () => {
  offset = 0;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => refresh().catch(showError), 170);
});
document.addEventListener('keydown', (event) => {
  if (event.key === '/' && !event.ctrlKey && !event.metaKey && !event.altKey &&
      !event.target.matches('input, textarea') && !document.querySelector('dialog[open]') && preferences.root) {
    event.preventDefault();
    $('search').focus();
  }
});
$('previous').addEventListener('click', () => { offset -= pageSize; refresh().catch(showError); });
$('next').addEventListener('click', () => { offset += pageSize; refresh().catch(showError); });

onSubmit('root-form', async () => {
  const result = await api('/api/root', { path: $('root-input').value });
  setPreferences(await api('/api/settings'));
  $('search').value = '';
  offset = 0;
  $('root-dialog').close();
  document.querySelector('[data-kind=""]').click();
  message(`已索引 ${result.total} 项素材${result.skipped ? `，跳过 ${result.skipped} 个无法读取的位置` : ''}。`);
});
onSubmit('watch-form', async () => {
  setPreferences(await api('/api/watch', { enabled: $('watch-toggle').checked, prefix: $('watch-prefix').value }));
  $('watch-dialog').close();
  message(preferences.watch ? '收件箱监看已开启。' : '收件箱监看已关闭。');
});
onSubmit('metadata-form', async () => {
  if (!selected) return;
  const item = await api(`/api/assets/${selected.id}`, { tags: $('tags').value, note: $('note').value });
  if (item.id === selected?.id) selected = item;
  await refresh();
  message('已保存标签和备注。');
});
onSubmit('import-form', async () => {
  const plan = importPlan;
  if (!plan) return;
  const files = [...$('import-files').files];
  const status = $('import-status');
  const progress = $('import-progress');
  const close = $('import-dialog').querySelector('[data-close]');
  const total = files.reduce((sum, file) => sum + file.size, 0) || 1;
  const prefix = $('import-prefix').value;
  let sent = 0;
  let succeeded = 0;
  const failures = [];
  importing = true;
  close.disabled = true;
  $('import-files').disabled = true;
  $('import-prefix').disabled = true;
  status.hidden = false;
  progress.hidden = false;
  progress.value = 0;
  try {
    for (const [index, file] of files.entries()) {
      status.textContent = `正在导入 ${file.name}`;
      try {
        await upload(file, prefix, plan.items[index].target, plan.root, (size) => { progress.value = Math.round((sent + size) / total * 100); });
        succeeded++;
      } catch (error) { failures.push(`${file.name}：${error.message}`); }
      sent += file.size;
      progress.value = Math.round(sent / total * 100);
    }
    if (succeeded) {
      offset = 0;
      $('search').value = '';
      document.querySelector('[data-kind=""]').click();
    }
    if (failures.length) {
      status.textContent = `已导入 ${succeeded} 项，${failures.length} 项失败。${failures.slice(0, 3).join('；')}`;
      if (succeeded) $('import-files').value = '';
      queueImportPreview();
    } else {
      $('import-dialog').close();
      message(`已导入并命名 ${succeeded} 项素材。`);
    }
  } finally {
    close.disabled = false;
    $('import-files').disabled = false;
    $('import-prefix').disabled = false;
    importing = false;
  }
});

$('scan-button').addEventListener('click', async () => {
  $('scan-button').disabled = true;
  try {
    const result = await api('/api/scan', {});
    await refresh();
    message(`已刷新 ${result.total} 项素材${result.skipped ? `，跳过 ${result.skipped} 个无法读取的位置` : ''}。`);
  } catch (error) { showError(error); }
  finally { $('scan-button').disabled = false; }
});
$('copy-path').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(selected.fullPath);
    message('已复制文件路径。');
  } catch (error) { showError(error); }
});
$('stop-button').addEventListener('click', async () => {
  try {
    await api('/api/shutdown', {});
    stopped = true;
    document.querySelectorAll('button, input, textarea').forEach((element) => { element.disabled = true; });
    message('应用已退出，可以关闭此页面。');
  } catch (error) { showError(error); }
});

let polling = false;
setInterval(async () => {
  if (!preferences.root || stopped || polling || importing) return;
  polling = true;
  try {
    const settings = await api('/api/settings');
    if (settings.error && settings.error !== preferences.error) message(settings.error, true);
    setPreferences(settings);
    await refresh();
  } catch (error) { showError(error); }
  finally { polling = false; }
}, 3500);

async function start() {
  setPreferences(await api('/api/settings'));
  await refresh();
}
start().catch(showError);
