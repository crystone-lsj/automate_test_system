const teamcity = 'http://10.16.102.154:8111';
const config = 'IOS_MonoRepo_Test_Build';
const host = 'com.aixuexi.gslearnwhat_smoke';
const pending = new Set();
const updatedWhilePending = new Set();

function validPage(pageUrl, buildId) {
  const url = URL.parse(pageUrl ?? '');
  return url?.origin === teamcity && url.pathname === `/buildConfiguration/${config}/${buildId}`;
}

function localMessage(message) {
  return chrome.runtime.sendNativeMessage(host, message);
}

async function processDownload(id) {
  if (pending.has(id)) {
    updatedWhilePending.add(id);
    return;
  }
  pending.add(id);
  const key = `ipa-${id}`;
  try {
    const job = (await chrome.storage.session.get(key))[key];
    if (!job) return;
    try {
      const [file] = await chrome.downloads.search({id});
      if (file?.state === 'in_progress') return;
      if (file?.state !== 'complete' || !file.exists || !file.bytesReceived) {
        throw new Error('IPA 下载未完成，请重新尝试。');
      }
      if (file.url !== job.url || file.bytesReceived !== job.size) {
        throw new Error('本机文件与这次构建发布的 IPA 不匹配。');
      }
      if (file.finalUrl && new URL(file.finalUrl).origin !== teamcity) {
        throw new Error('IPA 下载跳转到了其他站点。');
      }
      const result = await localMessage({action: 'launch', ipa: file.filename, name: job.name, size: job.size});
      if (!result.ok) throw new Error(result.message);
      await chrome.tabs.sendMessage(job.tabId, {buildId: job.buildId, name: job.name, text: '已打开本机启动器'}).catch(() => {});
    } catch (error) {
      await chrome.tabs.sendMessage(job.tabId, {buildId: job.buildId, name: job.name, text: error.message, error: true}).catch(() => {});
    }
    await chrome.storage.session.remove(key);
  } finally {
    pending.delete(id);
    if (updatedWhilePending.delete(id)) void processDownload(id);
  }
}

chrome.downloads.onChanged.addListener(({id, state}) => {
  if (state) void processDownload(id);
});

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (message.action === 'status') {
    (async () => {
      try {
        respond(await localMessage({action: 'status'}));
      } catch (error) {
        respond({ok: false, message: error.message});
      }
    })();
    return true;
  }
  if (message.action !== 'start') return;
  const senderOrigin = sender.origin ?? URL.parse(sender.url ?? '')?.origin;
  if (!Number.isInteger(sender.tab?.id) || sender.frameId !== 0 || senderOrigin !== teamcity
      || !/^\d+$/.test(message.buildId) || !validPage(message.pageUrl, message.buildId)) {
    respond({ok: false, message: '无法识别当前构建，请刷新构建详情页后再试。'});
    return;
  }
  if (!/^GSLearnwhat_[\w.-]+\.ipa$/i.test(message.name) || !Number.isSafeInteger(message.size) || message.size <= 0) {
    respond({ok: false, message: '这次构建的 IPA 名称或大小无效。'});
    return;
  }
  (async () => {
    const ready = await localMessage({action: 'ping'});
    if (!ready.ok) throw new Error(ready.message);
    const url = `${teamcity}/app/rest/builds/id:${message.buildId}/artifacts/content/${encodeURIComponent(message.name)}`;
    const completedFiles = await chrome.downloads.search({url, state: 'complete', exists: true});
    const existingFile = completedFiles.find(file => file.bytesReceived === message.size);
    const id = existingFile?.id ?? await chrome.downloads.download({
      url,
      filename: `GSLearnwhat-Smoke/${message.buildId}/${message.name}`,
      conflictAction: 'uniquify',
      saveAs: false,
    });
    await chrome.storage.session.set({[`ipa-${id}`]: {tabId: sender.tab.id, buildId: message.buildId, name: message.name, size: message.size, url}});
    respond({ok: true});
    await processDownload(id);
  })().catch(error => {
    const message = error.message.includes('native messaging host')
      ? '本机启动器不可用，请重新执行本机启动器安装。' : error.message;
    respond({ok: false, message});
  });
  return true;
});
