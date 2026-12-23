(() => {
  if (location.origin !== 'http://10.16.102.154:8111') return;
  const panelId = 'gslearnwhat-local-smoke';
  let activeBuild;
  let panel;
  let lookup;
  let refreshTimer;

  function buildPage() {
    const url = new URL(location.href);
    const match = /^\/buildConfiguration\/IOS_MonoRepo_Test_Build\/(\d+)$/.exec(url.pathname);
    const tab = url.searchParams.get('buildTab')?.toLowerCase() ?? 'overview';
    return match && ['overview', 'artifacts'].includes(tab) ? match[1] : null;
  }

  async function loadArtifacts(buildId, container, signal) {
    try {
      const buildPath = `/app/rest/builds/id:${buildId}`;
      const options = {headers: {Accept: 'application/json'}, signal};
      const buildResponse = await fetch(`${buildPath}?fields=status,state`, options);
      if (!buildResponse.ok) throw new Error('无法读取构建，请登录 TeamCity 后刷新页面。');
      const build = await buildResponse.json();
      const successful = build.state === 'finished' && build.status === 'SUCCESS';
      let artifacts = [];
      if (successful) {
        const artifactResponse = await fetch(`${buildPath}/artifacts/children?fields=file(name,size)`, options);
        if (!artifactResponse.ok) throw new Error('无法读取产物，请登录 TeamCity 后刷新页面。');
        artifacts = (await artifactResponse.json()).file ?? [];
      }
      const ipas = artifacts.filter(file => /^GSLearnwhat_[\w.-]+\.ipa$/i.test(file.name) && Number(file.size) > 0);
      container.replaceChildren();
      if (!ipas.length) {
        const row = document.createElement('div');
        row.className = 'gs-smoke-row';
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = '测试';
        button.disabled = true;
        const message = successful ? '这次构建没有可用的「学什么」IPA。' : '构建成功并发布 IPA 后即可测试。';
        row.append(button, message);
        container.append(row);
        if (build.state !== 'finished') {
          refreshTimer = setTimeout(() => void loadArtifacts(buildId, container, signal), 8000);
        }
      }
      for (const ipa of ipas) {
        const row = document.createElement('div');
        row.className = 'gs-smoke-row';
        const name = document.createElement('span');
        name.textContent = ipa.name;
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = '测试';
        button.dataset.ipa = ipa.name;
        const status = document.createElement('span');
        status.className = 'gs-smoke-status';
        status.setAttribute('role', 'status');
        button.addEventListener('click', async event => {
          if (!event.isTrusted || button.disabled) return;
          button.disabled = true;
          status.textContent = '正在下载 IPA…';
          try {
            const result = await chrome.runtime.sendMessage({
              action: 'start', buildId, name: ipa.name, size: Number(ipa.size), pageUrl: location.href,
            });
            if (!result?.ok) throw new Error(result?.message ?? 'Chrome 扩展没有响应，请刷新构建详情页后再试。');
          } catch (error) {
            status.textContent = error.message;
            button.disabled = false;
          }
        });
        row.append(name, button, status);
        container.append(row);
      }
    } catch (error) {
      if (!signal.aborted) container.textContent = error instanceof SyntaxError ? '请登录 TeamCity 后刷新页面。' : error.message;
    }
  }

  function refresh() {
    const buildId = buildPage();
    if (buildId !== activeBuild) {
      lookup?.abort();
      clearTimeout(refreshTimer);
      panel?.remove();
      panel = null;
      activeBuild = buildId;
    }
    if (!buildId || panel?.isConnected) return;
    const host = document.querySelector('main, [role="main"]');
    if (!host && !document.body) return;
    if (panel) {
      (host ?? document.body).prepend(panel);
      return;
    }
    panel = document.createElement('section');
    panel.id = panelId;
    panel.className = host ? '' : 'gs-smoke-floating';
    panel.setAttribute('aria-label', '本机真机冒烟');
    panel.textContent = '正在读取「学什么」IPA…';
    (host ?? document.body).prepend(panel);
    lookup = new AbortController();
    void loadArtifacts(buildId, panel, lookup.signal);
  }

  async function clearFinishedRunMessage() {
    if (!panel?.isConnected) return;
    try {
      const result = await chrome.runtime.sendMessage({action: 'status'});
      if (!result?.ok || result.running) return;
      for (const status of panel.querySelectorAll('.gs-smoke-status')) {
        if (/已有.*测试.*运行|结束后可再次点击/.test(status.textContent ?? '')) {
          status.textContent = '';
          const button = status.previousElementSibling;
          if (button instanceof HTMLButtonElement) button.disabled = false;
        }
      }
    } catch (_) {
      // A temporary native-messaging failure must not hide the last status.
    }
  }

  chrome.runtime.onMessage.addListener(message => {
    if (buildPage() !== message.buildId) return;
    const button = Array.from(panel?.querySelectorAll('button') ?? []).find(button => button.dataset.ipa === message.name);
    if (button) {
      button.nextElementSibling.textContent = message.text;
      button.disabled = false;
    }
  });

  let scheduled = false;
  new MutationObserver(() => {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => { scheduled = false; refresh(); });
  }).observe(document.body, {childList: true, subtree: true});
  setInterval(() => {
    refresh();
    void clearFinishedRunMessage();
  }, 1000);
  refresh();
})();
